#include "mcp_bridge/main_thread_executor.h"
#include "mcp_bridge/dialog_watch.h"

#include <algorithm>
#include <random>

thread_local bool MainThreadExecutor::tl_direct_mode_ = false;
thread_local MainThreadExecutor::WorkLabel MainThreadExecutor::tl_label_;
WPARAM MainThreadExecutor::s_execute_cookie_ = 0;
std::atomic<DWORD> MainThreadExecutor::s_main_thread_id_{0};
bool MainThreadExecutor::s_executing_ = false;
std::atomic<void (*)()> MainThreadExecutor::s_after_work_{nullptr};
std::atomic<bool (*)()> MainThreadExecutor::s_hold_{nullptr};
std::atomic<bool> MainThreadExecutor::s_held_{false};
std::deque<std::shared_ptr<MainThreadExecutor::WorkItem>> MainThreadExecutor::s_queue_;
std::chrono::steady_clock::duration MainThreadExecutor::s_stretch_{};
long long MainThreadExecutor::s_turn_since_ms_ = 0;
std::mutex MainThreadExecutor::s_waiting_mutex_;
std::unordered_map<UINT64, std::shared_ptr<MainThreadExecutor::WorkItem>> MainThreadExecutor::s_waiting_;
UINT64 MainThreadExecutor::s_last_id_ = 0;
std::atomic<bool> MainThreadExecutor::s_accepting_{true};
std::mutex MainThreadExecutor::s_stats_mutex_;
std::list<std::shared_ptr<MainThreadExecutor::Ticket>> MainThreadExecutor::s_pending_;
bool MainThreadExecutor::s_running_ = false;
MainThreadExecutor::WorkLabel MainThreadExecutor::s_running_label_;
std::chrono::steady_clock::time_point MainThreadExecutor::s_running_since_{};
std::atomic<unsigned long long> MainThreadExecutor::s_completed_{0};
std::atomic<long long> MainThreadExecutor::s_heartbeat_ms_{0};
std::atomic<long long> MainThreadExecutor::s_beat_posted_ms_{0};

static constexpr char kMaxExiting[] = "3ds Max is exiting; the request did not run";

MainThreadExecutor::~MainThreadExecutor() {
    Shutdown();
}

void MainThreadExecutor::EnableDirectMode() { tl_direct_mode_ = true; }
void MainThreadExecutor::DisableDirectMode() { tl_direct_mode_ = false; }
bool MainThreadExecutor::IsDirectMode() { return tl_direct_mode_; }

void MainThreadExecutor::Initialize() {
    // A previous Start/Stop cycle stopped accepting work; accept it again
    // before anything can post.
    {
        std::lock_guard<std::mutex> lock(s_waiting_mutex_);
        s_accepting_.store(true, std::memory_order_release);
    }

    // Initialize() is called from GUP::Start on the Max main thread, so this is
    // the thread that owns hwnd_ and pumps WM_MCP_EXECUTE. ExecuteSync uses it
    // to detect re-entrant calls already on the main thread.
    main_thread_id_ = GetCurrentThreadId();
    s_main_thread_id_.store(main_thread_id_, std::memory_order_release);

    // Generate a per-process cookie before the window exists. std::random_device
    // on MSVC is non-deterministic. Reject 0 so we have a single sentinel value
    // any unauthenticated sender will fail against.
    if (s_execute_cookie_ == 0) {
        std::random_device rd;
        uint64_t c = (static_cast<uint64_t>(rd()) << 32) ^ rd();
        if (c == 0) c = 0xC001'D00D'C0FFEEULL; // unreachable in practice
        s_execute_cookie_ = static_cast<WPARAM>(c);
    }

    // Register a hidden window class
    WNDCLASSEX wc = {};
    wc.cbSize = sizeof(WNDCLASSEX);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = GetModuleHandle(nullptr);
    wc.lpszClassName = L"MCPBridgeExecutor";

    wndclass_atom_ = RegisterClassEx(&wc);
    if (!wndclass_atom_) return;

    // Create hidden window — NOT HWND_MESSAGE so FindWindow/getChildHWND can
    // find it. The title is process-specific because MAXScript macroscripts
    // are persisted in a shared usermacros folder across Max instances.
    std::wstring window_title = L"MCPBridgeExecutor-" + std::to_wstring(GetCurrentProcessId());
    hwnd_ = CreateWindowEx(
        0, L"MCPBridgeExecutor", window_title.c_str(),
        0, 0, 0, 0, 0,
        nullptr,
        nullptr, GetModuleHandle(nullptr), nullptr
    );
    if (!hwnd_) return;
    health_hwnd_.store(hwnd_, std::memory_order_release);

    // Main-thread heartbeat for the health command (see kHeartbeatMs). Without
    // the timer the heartbeat stays 0 and health reports it unavailable instead
    // of calling a pumping main thread stale.
    s_beat_posted_ms_.store(0, std::memory_order_release);
    heartbeat_timer_ = CreateThreadpoolTimer(&HeartbeatTimerProc, this, nullptr);
    if (heartbeat_timer_) {
        s_heartbeat_ms_.store(SteadyNowMs(), std::memory_order_release);
        ULARGE_INTEGER due;
        due.QuadPart = static_cast<ULONGLONG>(-static_cast<LONGLONG>(kHeartbeatMs) * 10000);  // relative
        FILETIME due_time;
        due_time.dwLowDateTime = due.LowPart;
        due_time.dwHighDateTime = due.HighPart;
        SetThreadpoolTimer(heartbeat_timer_, &due_time, kHeartbeatMs, 0);
    }
}

void CALLBACK MainThreadExecutor::HeartbeatTimerProc(PTP_CALLBACK_INSTANCE, PVOID context, PTP_TIMER) {
    auto* self = static_cast<MainThreadExecutor*>(context);
    const HWND hwnd = self->health_hwnd_.load(std::memory_order_acquire);
    if (!hwnd) return;
    const long long now = SteadyNowMs();
    long long posted = s_beat_posted_ms_.load(std::memory_order_acquire);
    // One beat at a time, so a stuck main thread does not pile beats into its queue.
    if (posted != 0 && now - posted < kBeatRepostMs) return;
    if (!s_beat_posted_ms_.compare_exchange_strong(posted, now, std::memory_order_acq_rel)) return;
    if (!PostMessage(hwnd, WM_MCP_HEARTBEAT, s_execute_cookie_, 0)) {
        s_beat_posted_ms_.store(0, std::memory_order_release);
    }
}

void MainThreadExecutor::StopAccepting() {
    {
        std::lock_guard<std::mutex> lock(s_waiting_mutex_);
        s_accepting_.store(false, std::memory_order_release);
        for (auto& entry : s_waiting_) {
            WorkItem& item = *entry.second;
            std::lock_guard<std::mutex> item_lock(item.mutex);
            if (item.started || item.completed) continue;
            // Cancelled, so a queued copy never runs it.
            item.cancelled = true;
            item.work = nullptr;
            item.error = true;
            item.error_message = kMaxExiting;
            item.ticket->phase.store(kDone, std::memory_order_release);
            item.completed = true;
            item.cv.notify_all();
        }
    }
    // On the main thread, also discard the queued messages of those requests:
    // WndProc would skip them anyway (their callers stopped waiting), and an
    // empty queue is what the exit expects. Other threads see none of them.
    if (hwnd_) {
        MSG message;
        while (PeekMessage(&message, hwnd_, WM_MCP_EXECUTE, WM_MCP_EXECUTE, PM_REMOVE)) {
        }
    }
}

void MainThreadExecutor::Shutdown() {
    StopAccepting();
    health_hwnd_.store(nullptr, std::memory_order_release);
    if (heartbeat_timer_) {
        // Cancel pending callbacks and wait out a running one (it only posts).
        SetThreadpoolTimer(heartbeat_timer_, nullptr, 0, 0);
        WaitForThreadpoolTimerCallbacks(heartbeat_timer_, TRUE);
        CloseThreadpoolTimer(heartbeat_timer_);
        heartbeat_timer_ = nullptr;
    }
    if (hwnd_) {
        DestroyWindow(hwnd_);  // and its turn timer
        hwnd_ = nullptr;
    }
    s_queue_.clear();
    s_stretch_ = {};
    s_turn_since_ms_ = 0;
    s_held_.store(false, std::memory_order_release);
    s_heartbeat_ms_.store(0, std::memory_order_release);
    if (wndclass_atom_) {
        UnregisterClass(L"MCPBridgeExecutor", GetModuleHandle(nullptr));
        wndclass_atom_ = 0;
    }
}

std::string MainThreadExecutor::ExecuteSync(
    std::function<std::string()> work, DWORD timeout_ms) {

    // Already on the main thread (e.g. a handler that re-enters Dispatch).
    // Posting to ourselves would
    // block the only thread that can pump the message — a guaranteed deadlock
    // until timeout. Run inline; we are already where the work needs to run.
    if (main_thread_id_ != 0 && GetCurrentThreadId() == main_thread_id_) {
        return work();
    }

    // Max is exiting: the main thread is about to join this very thread, so
    // nothing will pump our message. Checked after the main-thread path so
    // teardown code running inline still works, and before direct mode so no
    // pipe thread touches a dying scene.
    if (!s_accepting_.load(std::memory_order_acquire)) {
        throw std::runtime_error(kMaxExiting);
    }

    // Direct mode: run on calling thread, skip main-thread roundtrip.
    // Used for read-only handlers on pipe worker threads.
    if (tl_direct_mode_) {
        DialogWatch::Guard guard(DialogWatch::RequestId(), DialogWatch::CommandType());
        return guard.Execute(work);
    }

    if (!hwnd_) {
        throw std::runtime_error("MainThreadExecutor not initialized");
    }

    auto item = std::make_shared<WorkItem>();
    item->work = std::move(work);
    item->request_id = DialogWatch::RequestId();
    item->command_type = DialogWatch::CommandType();
    item->ticket->label = tl_label_;
    item->ticket->posted_at = std::chrono::steady_clock::now();

    UINT64 id = 0;
    {
        std::lock_guard<std::mutex> waiting(s_waiting_mutex_);
        if (!s_accepting_.load(std::memory_order_acquire)) throw std::runtime_error(kMaxExiting);
        id = ++s_last_id_;
        s_waiting_.emplace(id, item);
    }
    // Leaves the table on every exit, after the item lock below is released.
    struct StopWaiting {
        UINT64 id;
        ~StopWaiting() {
            std::lock_guard<std::mutex> waiting(s_waiting_mutex_);
            s_waiting_.erase(id);
        }
    } stop_waiting{id};

    DialogWatch::MarkQueued();
    TrackPending(item);
    if (!PostMessage(hwnd_, WM_MCP_EXECUTE, s_execute_cookie_, static_cast<LPARAM>(id))) {
        item->ticket->phase.store(kDone, std::memory_order_release);
        throw std::runtime_error("Failed to post work to main thread");
    }

    // Wait for main thread to complete the work
    std::unique_lock<std::mutex> lock(item->mutex);
    bool finished = item->cv.wait_for(lock,
        std::chrono::milliseconds(timeout_ms),
        [&] { return item->completed; });

    if (!finished) {
        if (!item->started) {
            // A timed-out queued mutation must never execute later, after the
            // caller has left (its lambda may also capture stack references).
            // Drop the closure now, while its request is still in flight: the
            // item itself may wait in the queue much longer,
            // past a core reload, and must not keep anything of the core.
            item->cancelled = true;
            item->work = nullptr;
            item->ticket->phase.store(kDone, std::memory_order_release);
            throw std::runtime_error("Main thread execution timed out before starting; queued work cancelled");
        }
        // Running SDK work is not safely interruptible. Keep its caller and
        // captured references alive until it exits. The pipe client's timeout
        // reports an unknown outcome without replaying; dialog recovery uses a
        // separate connection and remains available while we wait here.
        item->cv.wait(lock, [&] { return item->completed; });
    }

    if (item->error) {
        throw std::runtime_error(item->error_message);
    }

    return item->result;
}

LRESULT CALLBACK MainThreadExecutor::WndProc(
    HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {

    // WM_MCP_EXECUTE + 1 with small wParam commands: macroscript actions.
    if (msg == WM_MCP_EXECUTE + 1) {
        if (wp == 2) {
            extern void ClaimNativeInstance();
            ClaimNativeInstance();
        }
        return 0;
    }

    if (msg == WM_MCP_HEARTBEAT) {
        if (wp == s_execute_cookie_) {
            s_heartbeat_ms_.store(SteadyNowMs(), std::memory_order_release);
            s_beat_posted_ms_.store(0, std::memory_order_release);
            if (!s_executing_) Held();
            if (s_turn_since_ms_ != 0 && SteadyNowMs() - s_turn_since_ms_ >= kLongestTurnMs) EndTurn(hwnd);
        }
        return 0;
    }

    if (msg == WM_TIMER && wp == kTurnTimer) {
        const long long theirs = std::chrono::duration_cast<std::chrono::milliseconds>(s_stretch_).count();
        if (s_turn_since_ms_ == 0 || !UserIsWorking() ||
            SteadyNowMs() - s_turn_since_ms_ >= (std::min)(theirs, kLongestTurnMs)) {
            EndTurn(hwnd);
        }
        return 0;
    }

    if (msg == WM_MCP_EXECUTE) {
        // Reject any sender that doesn't know our per-process cookie. lParam
        // is a request id; a request nobody waits on any more is skipped.
        if (wp != s_execute_cookie_) return 0;

        std::shared_ptr<WorkItem> item;
        {
            std::lock_guard<std::mutex> waiting(s_waiting_mutex_);
            auto found = s_waiting_.find(static_cast<UINT64>(lp));
            if (found == s_waiting_.end()) return 0;
            item = found->second;
        }

        // Delivered by a nested message pump while another item is running
        // (SDK work can pump: progress UI, redraws, deferred plugin loads).
        // Running it here would interleave theHold transactions on the global
        // undo system. It waits; the outer invocation runs it after its item.
        s_queue_.push_back(std::move(item));
        if (!s_executing_ && s_turn_since_ms_ == 0) RunQueue(hwnd);
        return 0;
    }
    return DefWindowProc(hwnd, msg, wp, lp);
}

bool MainThreadExecutor::Held() {
    const auto under_way = s_hold_.load(std::memory_order_acquire);
    const bool held = under_way && under_way();
    s_held_.store(held, std::memory_order_release);
    return held;
}

void MainThreadExecutor::RunQueue(HWND hwnd) {
    while (!s_queue_.empty()) {
        if (Held()) {
            SetTimer(hwnd, kTurnTimer, kHeldPollMs, nullptr);  // without one the heartbeat asks again
            s_turn_since_ms_ = SteadyNowMs();
            return;
        }
        if (s_stretch_ >= std::chrono::milliseconds(kStretchMs)) {
            if (SetTimer(hwnd, kTurnTimer, kTurnPollMs, nullptr)) {
                s_turn_since_ms_ = SteadyNowMs();
                return;
            }
            s_stretch_ = {};  // no timer to be had: go on rather than stop
        }
        const auto item = std::move(s_queue_.front());
        s_queue_.pop_front();
        const auto started = std::chrono::steady_clock::now();
        s_executing_ = true;
        RunWorkItem(item);
        s_executing_ = false;
        s_stretch_ += std::chrono::steady_clock::now() - started;
    }
}

void MainThreadExecutor::EndTurn(HWND hwnd) {
    KillTimer(hwnd, kTurnTimer);
    s_turn_since_ms_ = 0;
    if (s_executing_) return;  // a timer message that is not ours, inside an item's own message loop
    s_stretch_ = {};
    RunQueue(hwnd);
}

// Whether the user's last input is fresh and went to this 3ds Max.
bool MainThreadExecutor::UserIsWorking() {
    DWORD process = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &process);
    LASTINPUTINFO last = {sizeof(last)};
    return process == GetCurrentProcessId() && GetLastInputInfo(&last) &&
           GetTickCount() - last.dwTime < kUserIdleMs;
}

void MainThreadExecutor::RunWorkItem(const std::shared_ptr<WorkItem>& item) {
    std::function<std::string()> work;
    {
        std::lock_guard<std::mutex> lock(item->mutex);
        // Cancelled: its caller timed out while it was queued, or Max is
        // exiting; either way the caller already dropped the closure.
        if (item->cancelled || item->completed) return;
        item->started = true;
        item->ticket->phase.store(kRunning, std::memory_order_release);
        work = std::move(item->work);
        item->work = nullptr;
    }
    SetRunning(item.get());
    std::string result, error;
    try {
        DialogWatch::Guard guard(item->request_id, item->command_type);
        result = guard.Execute(work);
    } catch (const std::exception& e) {
        error = e.what();
    } catch (...) {
        error = "Unknown exception on main thread";
    }
    SetRunning(nullptr);
    if (const auto hook = s_after_work_.load(std::memory_order_acquire)) {
        try { hook(); } catch (...) {}
    }
    // Destroy the closure before its caller resumes, so nothing it captured
    // outlives the request that created it.
    work = nullptr;
    {
        std::lock_guard<std::mutex> lock(item->mutex);
        item->result = std::move(result);
        item->error = !error.empty();
        item->error_message = std::move(error);
        item->ticket->phase.store(kDone, std::memory_order_release);
        s_completed_.fetch_add(1, std::memory_order_relaxed);
        item->completed = true;
    }
    item->cv.notify_all();
}

long long MainThreadExecutor::SteadyNowMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

void MainThreadExecutor::TrackPending(const std::shared_ptr<WorkItem>& item) {
    std::lock_guard<std::mutex> lock(s_stats_mutex_);
    // Prune finished entries here too so the list stays tiny without a reader.
    s_pending_.remove_if([](const std::shared_ptr<Ticket>& ticket) {
        return ticket->phase.load(std::memory_order_acquire) != kQueued;
    });
    s_pending_.push_back(item->ticket);
}

void MainThreadExecutor::SetRunning(const WorkItem* item) {
    std::lock_guard<std::mutex> lock(s_stats_mutex_);
    s_running_ = item != nullptr;
    s_running_label_ = item ? item->ticket->label : WorkLabel{};
    s_running_since_ = item ? std::chrono::steady_clock::now()
                            : std::chrono::steady_clock::time_point{};
}

MainThreadExecutor::Health MainThreadExecutor::GetHealth() const {
    Health health;
    const HWND hwnd = health_hwnd_.load(std::memory_order_acquire);
    health.initialized = hwnd != nullptr;
    health.shutting_down = IsShuttingDown();
    health.completed = s_completed_.load(std::memory_order_relaxed);
    // IsHungAppWindow only reads the owner thread's input bookkeeping; it never
    // sends a message, so it is safe while the main thread is blocked.
    health.executor_window_hung = hwnd != nullptr && IsHungAppWindow(hwnd) != FALSE;

    health.heartbeat_age_ms = HeartbeatAgeMs();
    health.held = s_held_.load(std::memory_order_acquire);

    const auto now = std::chrono::steady_clock::now();
    auto age_ms = [&now](std::chrono::steady_clock::time_point since) {
        return static_cast<long long>(
            std::chrono::duration_cast<std::chrono::milliseconds>(now - since).count());
    };

    std::lock_guard<std::mutex> lock(s_stats_mutex_);
    if (s_running_) {
        health.running = true;
        health.running_label = s_running_label_;
        health.running_ms = age_ms(s_running_since_);
    }
    for (auto it = s_pending_.begin(); it != s_pending_.end();) {
        const Ticket& ticket = **it;
        if (ticket.phase.load(std::memory_order_acquire) != kQueued) {
            it = s_pending_.erase(it);
            continue;
        }
        ++health.queued;
        const long long waited = age_ms(ticket.posted_at);
        if (waited > health.oldest_queued_ms) {
            health.oldest_queued_ms = waited;
            health.oldest_queued_label = ticket.label;
        }
        ++it;
    }
    return health;
}
