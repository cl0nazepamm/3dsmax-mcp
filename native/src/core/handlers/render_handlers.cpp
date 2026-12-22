#include "mcp_bridge/native_handlers.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/core_bridge.h"
#include "mcp_bridge/capture_region.h"
#include "mcp_bridge/node_ref.h"

#include <notify.h>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <filesystem>
#include <mutex>
#include <fstream>
#include <sstream>
#include <algorithm>
#include <thread>
#include <utility>
#include <vector>

using json = nlohmann::json;
using namespace HandlerHelpers;

namespace {

// Ends the render RenderScene holds the main thread with: when its time is over, or
// when render_cancel asks.
//
// Interface::AbortRender() reaches only a render of Render Setup. MAXScript's render()
// takes messages off the main thread's queue whenever the renderer reports progress and
// stops at an Esc key press, so that is what this posts: to the thread, not to a window,
// so nothing else answers it. A renderer that is not listening yet gets it again.
class RenderStop {
public:
    enum class Why { None, TimeLimit, Cancelled };

    // On the main thread; limitSeconds 0 is no limit.
    explicit RenderStop(double limitSeconds)
        : limit_(static_cast<long long>(limitSeconds * 1000)), watcher_([this] { Watch(); }) {
        std::lock_guard<std::mutex> lock(mutex_);
        outer_ = running_;
        running_ = this;
    }

    ~RenderStop() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            running_ = outer_;
            over_ = true;
        }
        wake_.notify_all();
        watcher_.join();
        if (why_ == Why::None) return;
        // An Esc this render did not take must not stop what 3ds Max does next. The
        // window -1 is the messages posted to the thread itself.
        MSG msg;
        while (PeekMessageW(&msg, reinterpret_cast<HWND>(static_cast<INT_PTR>(-1)), WM_KEYDOWN, WM_KEYDOWN, PM_REMOVE)) {
            if (msg.message == WM_QUIT) {
                PostQuitMessage(static_cast<int>(msg.wParam));
                break;
            }
        }
    }

    RenderStop(const RenderStop&) = delete;
    RenderStop& operator=(const RenderStop&) = delete;

    // Why the render was told to stop, or None.
    Why Asked() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return why_;
    }

    double Seconds() const {
        const std::chrono::duration<double> ran = std::chrono::steady_clock::now() - started_;
        return std::round(ran.count() * 10) / 10;
    }

    // From any thread: true when a render of RenderScene is running and was told to stop.
    static bool CancelRunning() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!running_) return false;
        if (running_->why_ == Why::None) running_->why_ = Why::Cancelled;
        running_->wake_.notify_all();
        return true;
    }

private:
    void Watch() {
        std::unique_lock<std::mutex> lock(mutex_);
        const auto asked = [this] { return over_ || why_ != Why::None; };
        if (limit_.count() <= 0) wake_.wait(lock, asked);
        else if (!wake_.wait_for(lock, limit_, asked)) why_ = Why::TimeLimit;
        while (!over_) {
            // A render started inside this one is not the one to stop.
            if (running_ == this) PostThreadMessageW(mainThread_, WM_KEYDOWN, VK_ESCAPE, 1);
            wake_.wait_for(lock, std::chrono::seconds(1), [this] { return over_; });
        }
    }

    static inline std::mutex mutex_;
    static inline RenderStop* running_ = nullptr;

    const DWORD mainThread_ = GetCurrentThreadId();
    const std::chrono::steady_clock::time_point started_ = std::chrono::steady_clock::now();
    const std::chrono::milliseconds limit_;
    std::condition_variable wake_;
    RenderStop* outer_ = nullptr;
    Why why_ = Why::None;
    bool over_ = false;
    std::thread watcher_;  // last: it reads the others from its first moment
};

// When a file was written and its size, to tell what this render wrote from what was there.
std::pair<std::filesystem::file_time_type, std::uintmax_t> FileStamp(const std::string& path) {
    std::error_code missing;
    const std::filesystem::path file(Utf8ToWide(path));
    return {std::filesystem::last_write_time(file, missing), std::filesystem::file_size(file, missing)};
}

}  // namespace

// ── native:render_scene ─────────────────────────────────────────
std::string NativeHandlers::RenderScene(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&]() -> std::string {
        json p = params.empty() ? json::object() : json::parse(params, nullptr, false);

        int width = p.value("width", 1920);
        int height = p.value("height", 1080);
        std::string outputPath = p.value("output_path", "");
        if (width < 1 || height < 1 || width > 32768 || height > 32768)
            throw std::runtime_error(StructuredErrorPayload("BAD_PARAM", "Render size must be 1..32768 pixels."));
        double timeLimit = 0;
        if (p.contains("time_limit") && !p["time_limit"].is_null()) {
            if (p["time_limit"].is_number()) timeLimit = p["time_limit"].get<double>();
            if (!(timeLimit > 0))
                throw std::runtime_error(StructuredErrorPayload("BAD_PARAM", "time_limit is a number of seconds above 0."));
            timeLimit = (std::min)(timeLimit, 7.0 * 24 * 3600);
        }

        // Build MAXScript render command — the SDK render API is complex
        // and MAXScript's render() function handles all the boilerplate
        std::string script = "picture = render outputWidth:" + std::to_string(width) +
                             " outputHeight:" + std::to_string(height) +
                             " vfb:true cancelled:&mcpRenderCancelled";

        // Without a camera MAXScript renders the active viewport, which is
        // whatever the user last clicked. A camera makes the frame repeatable.
        INode* camera = nullptr;
        if (p.contains("camera") && !p["camera"].is_null() && p["camera"] != "") {
            camera = NodeRefs::Resolve(p["camera"]);
            const ObjectState state = camera->EvalWorldState(GetCOREInterface()->GetTime());
            if (!state.obj || state.obj->SuperClassID() != CAMERA_CLASS_ID)
                throw std::runtime_error(StructuredErrorPayload("BAD_PARAM",
                    "'" + WideToUtf8(camera->GetName()) + "' is not a camera. Pass a camera node, or no camera to render the active viewport."));
            script += " camera:" + NodeScriptRef(camera);
        }
        if (p.contains("frame") && p["frame"].is_number())
            script += " frame:" + std::to_string(p["frame"].get<int>());

        if (!outputPath.empty()) {
            script += " outputFile:\"" + JsonEscape(outputPath) + "\"";
        }

        // Renderer settings for this render alone.
        if (p.contains("during") && p["during"].is_object() && !p["during"].empty()) {
            std::string set, restore, before;
            for (const auto& [name, value] : p["during"].items()) {
                const bool word = !name.empty() && name.find_first_not_of(
                    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") == std::string::npos;
                if (!word || !(value.is_boolean() || value.type() == json::value_t::string))
                    throw std::runtime_error(StructuredErrorPayload("BAD_PARAM", "during takes renderer settings: true, false or text."));
                before += (before.empty() ? "r." : ", r.") + name;
                const std::string index = std::to_string(std::count(before.begin(), before.end(), ',') + 1);
                set += "r." + name + " = " + (value.is_boolean() ? (value.get<bool>() ? "true" : "false")
                                                                 : "\"" + JsonEscape(value.get<std::string>()) + "\"") + "; ";
                restore += "r." + name + " = (if was[" + index + "] == undefined then \"\" else was[" + index + "]); ";
            }
            script = "with undo off (local r = renderers.current, was = #(" + before + "), failed; try (" + set + script +
                     ") catch (failed = getCurrentException()); " + restore + "if failed != undefined do throw failed)";
        }

        // The picture of a stopped render waits in a global: the renderer wrote no file of it.
        script = "(global mcpRenderCancelled = false, mcpStoppedRender = undefined; local picture; " + script +
                 "; if mcpRenderCancelled == true then (mcpStoppedRender = picture; \"stopped\") else \"rendered\")";

        const auto before = FileStamp(outputPath);
        std::string status, failure;
        RenderStop::Why why;
        double seconds;
        {
            RenderStop stop(timeLimit);
            try {
                status = RunMAXScriptChecked(script);
            } catch (const std::exception& ex) {
                // A renderer may call it an error that it was stopped.
                if (stop.Asked() == RenderStop::Why::None) throw;
                status = "stopped";
                failure = ex.what();
            }
            why = stop.Asked();
            seconds = stop.Seconds();
        }
        const bool stopped = status == "stopped";
        const auto written = [&] {
            const auto now = FileStamp(outputPath);
            return now.second != static_cast<std::uintmax_t>(-1) && now != before;
        };
        if (stopped) {
            const std::string save = outputPath.empty() || written() ? "" : "if classOf picture == BitMap do (local soFar = copy picture; soFar.filename = \"" +
                JsonEscape(outputPath) + "\"; save soFar quiet:true; close soFar)";
            try {
                RunMAXScriptChecked("(global mcpStoppedRender; local picture = mcpStoppedRender; mcpStoppedRender = undefined; " + save + "; true)");
            } catch (const std::exception& ex) {
                if (failure.empty()) failure = ex.what();
            }
        }

        json result;
        result["status"] = stopped ? "stopped" : "rendered";
        result["seconds"] = seconds;
        if (stopped) {
            // The user's own Esc is a cancel too.
            result["why"] = why == RenderStop::Why::TimeLimit ? "time_limit" : "cancelled";
            if (why == RenderStop::Why::TimeLimit) result["time_limit"] = timeLimit;
            if (!failure.empty()) result["message"] = failure;
        }
        result["width"] = width;
        result["height"] = height;
        result["view"] = camera ? "camera" : "active_viewport";
        if (camera) result["camera"] = NodeIdentityJson(camera);
        if (!outputPath.empty() && written()) {
            result["outputFile"] = outputPath;
            if (stopped) result["partial"] = true;
        }
        return result.dump();
    }, 300000); // 5 minute timeout for rendering
}

// ── native:render_start — deferred render + filesystem done-signal ──────────
//
// A production render blocks Max's main thread, and the bridge runs on that
// thread, so completion CANNOT be reported by asking Max. Instead the bridge
// registers Max's own NOTIFY_POST_RENDER and writes a small signal file at the
// exact completion event. An external watcher reacts to that file — nothing
// polls Max, nothing runs inside Max except the render itself.
//
// The armed job, its notifications and the signal writer belong to the shell
// (render_host.cpp); these handlers reach them through McpHost::RenderHost.

std::string NativeHandlers::RenderStart(const std::string& params, MCPBridgeGUP* gup) {
    // This does NOT fire a render — firing a render from the bridge is what made
    // Max loop (a second render auto-starting after the first). It only ARMS the
    // done-signal ("the pinger"): it reads Render Setup for the completion report
    // and records job_id + signal_path, so that when the NEXT render finishes —
    // fired externally by the agent's `max quick render` (execute_maxscript) or by
    // the user hitting Render — NOTIFY_POST_RENDER (OnPostRender, below) writes the
    // signal file the external watcher waits on. Arming is fast; nothing blocks.
    std::string out = gup->GetExecutor().ExecuteSync([params]() -> std::string {
        json p = params.empty() ? json::object() : json::parse(params, nullptr, false);
        std::string jobId      = p.value("job_id", "");
        std::string signalPath = p.value("signal_path", "");
        if (jobId.empty() || signalPath.empty())
            return std::string("ERROR: job_id and signal_path required");

        // One render_start at a time. All arming happens on the main thread, so
        // this check cannot race with another start.
        {
            std::string activeJob;
            if (McpHost::RenderHost::ActiveJob(activeJob))
                return std::string("BUSY:") + activeJob;
        }

        // One read, no mutation: the Render Setup time configuration + output,
        // so the render honors what the agent (or user) already set up.
        std::string info = RunMAXScript(
            "((rendTimeType as integer) as string) + \"|\" + "
            "((rendStart.frame as integer) as string) + \"|\" + "
            "((rendEnd.frame as integer) as string) + \"|\" + "
            "((animationRange.start.frame as integer) as string) + \"|\" + "
            "((animationRange.end.frame as integer) as string) + \"|\" + "
            "((sliderTime.frame as integer) as string) + \"|\" + "
            "(rendNThFrame as string) + \"|\" + rendOutputFilename");
        if (info.rfind(MaxScriptErrorSentinel(), 0) == 0)
            return std::string("ERROR: could not read render settings: ") + info;

        int fields[7] = {1, 0, 0, 0, 0, 0, 1};
        std::string output;
        {
            size_t pos = 0;
            bool parsed = true;
            for (int i = 0; i < 7; ++i) {
                size_t bar = info.find('|', pos);
                if (bar == std::string::npos) { parsed = false; break; }
                try { fields[i] = std::stoi(info.substr(pos, bar - pos)); } catch (...) {}
                pos = bar + 1;
            }
            if (parsed) output = info.substr(pos);
        }
        const int timeType = fields[0];
        const int nth      = (fields[6] >= 1) ? fields[6] : 1;

        // Honor rendTimeType. Rendering rendStart..rendEnd unconditionally made
        // a scene configured for a single frame re-render its stale animation
        // range on every call.
        int fromFrame = fields[1], toFrame = fields[2];
        bool single = false;
        if (timeType == 1) { single = true; fromFrame = toFrame = fields[5]; }
        else if (timeType == 2) { fromFrame = fields[3]; toFrame = fields[4]; }
        // timeType 3 (range) and 4 (frame pickup — render() cannot take a
        // pickup list; the specified range is the nearest match) use rendStart..rendEnd.

        int expected = single ? 1
            : (toFrame >= fromFrame) ? ((toFrame - fromFrame) / nth + 1) : 0;

        // Arm the pinger — do NOT render here. Firing a render from the bridge is
        // what looped; this handler no longer fires anything. It only records the
        // job so that when the NEXT render finishes (fired externally via
        // execute_maxscript's `max quick render`, or by the user hitting Render),
        // OnPostRender writes the signal file to signal_path.
        //
        // Arm LAST — no error path above may leave a half-armed job.
        McpHost::RenderHost::Arm(jobId, output, signalPath, expected);

        // No frame count is reported at arm time — it would be a guess (the render
        // is fired externally and may differ from this reading). The real count
        // lands in the completion signal as frames_rendered.
        json ok;
        ok["status"] = "armed";
        ok["job_id"] = jobId;
        ok["output"] = output;
        ok["signal_path"] = signalPath;
        return ok.dump();
    }, 60000);  // arming only — fast; no render runs inside this call

    if (out.rfind("BUSY:", 0) == 0) {
        json e;
        e["status"] = "error";
        e["error"] = "a render_start job is already in flight";
        e["active_job_id"] = out.substr(5);
        e["hint"] = "wait for its done-signal (action=status) before starting another render";
        return e.dump();
    }
    if (out.rfind("ERROR", 0) == 0) {
        json e;
        e["status"] = "error";
        e["error"] = out;
        return e.dump();
    }
    return out;
}

// ── native:render_cancel — abort the in-flight render ───────────────────────
//
// Deliberately NOT marshaled to the main thread: while a render runs, the main
// thread is the render, so an ExecuteSync would queue behind the very job it is
// trying to kill. Interface::AbortRender() only raises the abort flag that the
// render pipeline polls between buckets/frames (the same flag the Cancel button
// and Esc set). The public SDK does not document a cross-thread guarantee for
// this API. Keep this isolated cooperative request; never invoke renderer
// shutdown or arbitrary renderer methods on this worker thread. A render that
// RenderScene started does not read that flag; its own RenderStop ends it.
std::string NativeHandlers::RenderCancel(const std::string& params, MCPBridgeGUP* /*gup*/) {
    const auto p=params.empty() ? json::object() : json::parse(params);
    const auto expectedJob=p.value("job_id","");
    json j;
    // The shell holds the job lock across the check, the report and AbortRender().
    const auto job=McpHost::RenderHost::Cancel(expectedJob);
    {
        if(job.outcome==kMcpRenderCancelRefused)
            return json({{"status","not_cancelled"},{"cancel_requested",false},
                {"error","Render job is no longer active or does not match; no global abort was sent"}}).dump();
        j["had_active_job"] = job.hadActiveJob;
        if (job.hadActiveJob) {
            j["job_id"] = job.jobId;
            j["frames_done"] = job.framesDone;
            j["frames_expected"] = job.framesExpected;
        }
    }
    const bool scene_render = RenderStop::CancelRunning();
    j["render_scene_running"] = scene_render;

    if (job.outcome==kMcpRenderCancelNoInterface) {
        j["status"] = "error";
        j["error"] = "core interface unavailable";
        return j.dump();
    }

    j["status"] = "cancelling";
    j["cancel_requested"] = true;
    j["stopped"] = nullptr;
    j["hint"] = scene_render ? "The render stops when its renderer next reports progress. The script that started it then "
                "gets status 'stopped' and the picture so far." :
                "Cancellation requested through Max's abort flag. The renderer must poll it; "
                "this response does not confirm that rendering has stopped. "
                "A completion notification alone does not distinguish cancellation from success.";
    return j.dump();
}

// Capture first, preserving the displayed partial image if Cancel closes the
// framebuffer. Both operations stay on one Max connection and skip its UI queue.
std::string NativeHandlers::RenderCancelCapture(const std::string& params, MCPBridgeGUP* gup) {
    const auto p=json::parse(params);
    if(p.value("job_id","").empty()) throw std::runtime_error("cancel_capture requires the armed render job_id");
    const auto target=p.value("target","vray_vfb");
    if(target!="vray_vfb" && target!="corona_vfb" && target!="fstorm_vfb" && target!="screen") throw std::runtime_error("Unknown capture target");
    if(p.contains("crop")) CaptureRegion::Crop({0,0,131072,131072},p.at("crop"));
    json out={{"capture",nullptr},{"captured_before_cancel",true},{"stopped",nullptr},{"converged",nullptr}};
    try { out["capture"]=json::parse(CaptureScreen(p.dump(),gup)); }
    catch(const std::exception& ex) { out["capture_error"]=ex.what(); }
    out["cancellation"]=json::parse(RenderCancel(p.dump(),gup));
    out["hint"]="Window captures exclude overlaps; screen captures show desktop pixels. Check the done-signal separately; cancellation is cooperative. "
        "This command does not start rendering or change a running renderer's sampler/denoiser.";
    return out.dump();
}
