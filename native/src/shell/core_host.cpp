// Shell side of the boundary: the McpHostApi table over the shell's services.
// The core's lifecycle and request routing live in core_control.cpp.
#include "mcp_bridge/core_host.h"
#include "mcp_bridge/core_api.h"
#include "mcp_bridge/host_api.h"
#include "mcp_bridge/main_thread_executor.h"
#include "mcp_bridge/dialog_watch.h"
#include "mcp_bridge/scene_changes.h"
#include "mcp_bridge/gdiplus_runtime.h"
#include "mcp_bridge/agent_viewport.h"
#include "mcp_bridge/render_host.h"
#include "mcp_bridge/undo_records.h"

#include <cstring>
#include <stdexcept>
#include <type_traits>

namespace {

// ── Host services ────────────────────────────────────────────────
// Each runs one shell call for the core; no exception crosses back.
template <typename Body>
int Guarded(McpSink error, Body&& body) noexcept {
    try {
        body();
        return 0;
    } catch (const std::exception& e) {
        McpWriteText(error, e.what());
    } catch (...) {
        McpWriteText(error, "Unknown exception in a bridge host service");
    }
    return 1;
}

nlohmann::json ParseArgument(const char* text, size_t length) {
    return nlohmann::json::parse(std::string(text, length));
}

MainThreadExecutor* Executor(void* ctx) { return static_cast<MainThreadExecutor*>(ctx); }

// MainThreadExecutor
int IsMainThread(void* ctx) {
    return Executor(ctx) && Executor(ctx)->IsOwnThread() ? 1 : 0;
}

int ExecuteSync(void* ctx, McpWorkFn work, void* workCtx, unsigned long timeoutMs, McpSink result,
                McpSink error) {
    return Guarded(error, [&] {
        // Same message as an uninitialized MainThreadExecutor.
        if (!Executor(ctx)) throw std::runtime_error("MainThreadExecutor not initialized");
        McpWrite(result, Executor(ctx)->ExecuteSync([work, workCtx]() -> std::string {
            std::string text, failure;
            if (work(workCtx, McpStringSink(text), McpStringSink(failure)) != 0)
                throw std::runtime_error(failure);
            return text;
        }, timeoutMs));
    });
}

void SetDirectMode(void*, int enabled) {
    if (enabled) MainThreadExecutor::EnableDirectMode();
    else MainThreadExecutor::DisableDirectMode();
}

int GetDirectMode(void*) { return MainThreadExecutor::IsDirectMode() ? 1 : 0; }

// DialogWatch
void* BeginRequest(void*, const char* requestId, size_t requestIdLen, const char* commandType,
                   size_t commandTypeLen, McpSink error) {
    DialogWatch::RequestContext* request = nullptr;
    Guarded(error, [&] {
        request = new DialogWatch::RequestContext(std::string(requestId, requestIdLen),
                                                  std::string(commandType, commandTypeLen));
    });
    return request;
}

void EndRequest(void*, void* request) {
    delete static_cast<DialogWatch::RequestContext*>(request);
}

int ThrowIfDialogDismissed(void*, McpSink error) {
    return Guarded(error, [] { DialogWatch::ThrowIfDismissed(); });
}

int OpenDialogs(void*, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, DialogWatch::OpenDialogs().dump()); });
}

int DialogControl(void*, const char* command, size_t commandLen, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, DialogWatch::Control(std::string(command, commandLen))); });
}

// SceneChanges
int SceneChangesSeq(void*, unsigned long long* seq, McpSink error) {
    return Guarded(error, [&] { *seq = SceneChanges::Seq(); });
}

int SceneChangesNote(void*, const char* type, size_t typeLen, const char* details, size_t detailsLen,
                     McpSink error) {
    return Guarded(error, [&] { SceneChanges::Note(std::string(type, typeLen), ParseArgument(details, detailsLen)); });
}

int SceneChangesSince(void*, unsigned long long since, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, SceneChanges::Since(since).dump()); });
}

int SceneChangesReset(void*, McpSink error) {
    return Guarded(error, [] { SceneChanges::Reset(); });
}

unsigned long long SceneChangesEpoch(void*) { return SceneChanges::Epoch(); }

// GdiPlusRuntime
int GdiplusEnsureStarted(void*, int* started, McpSink error) {
    return Guarded(error, [&] { *started = GdiPlusRuntime::EnsureStarted() ? 1 : 0; });
}

// AgentViewport
static_assert(std::is_trivially_copyable_v<AgentViewport::CameraState>,
              "McpAgentCameraState copies AgentViewport::CameraState as bytes");
static_assert(sizeof(AgentViewport::CameraState) <= sizeof(McpAgentCameraState::bytes) &&
              alignof(AgentViewport::CameraState) <= alignof(McpAgentCameraState),
              "McpAgentCameraState is too small for AgentViewport::CameraState");

int AgentViewportIsOwned(void*, int* owned, McpSink error) {
    return Guarded(error, [&] { *owned = AgentViewport::IsOwned() ? 1 : 0; });
}

int AgentViewportIsRequested(void*, const char* params, size_t paramsLen, int* requested, McpSink error) {
    return Guarded(error, [&] { *requested = AgentViewport::IsRequested(ParseArgument(params, paramsLen)) ? 1 : 0; });
}

int AgentViewportExecute(void*, const char* params, size_t paramsLen, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, AgentViewport::Execute(ParseArgument(params, paramsLen)).dump()); });
}

int AgentViewportGet(void*, ViewExp** view, McpSink error) {
    return Guarded(error, [&] { *view = &AgentViewport::Get(); });
}

int AgentViewportRedraw(void*, McpSink error) {
    return Guarded(error, [] { AgentViewport::Redraw(); });
}

int AgentViewportSnapshot(void*, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, AgentViewport::Snapshot().dump()); });
}

int AgentViewportConfigure(void*, const char* params, size_t paramsLen, McpSink error) {
    return Guarded(error, [&] { AgentViewport::Configure(ParseArgument(params, paramsLen)); });
}

int AgentViewportSaveCamera(void*, McpAgentCameraState* state, McpSink error) {
    return Guarded(error, [&] {
        const AgentViewport::CameraState saved = AgentViewport::SaveCamera();
        std::memcpy(state->bytes, &saved, sizeof(saved));
    });
}

int AgentViewportRestoreCamera(void*, const McpAgentCameraState* state, McpSink error) {
    return Guarded(error, [&] {
        AgentViewport::CameraState saved;
        std::memcpy(&saved, state->bytes, sizeof(saved));
        AgentViewport::RestoreCamera(saved);
    });
}

int AgentViewportProject(void*, const char* points, size_t pointsLen, McpSink out, McpSink error) {
    return Guarded(error, [&] { McpWrite(out, AgentViewport::Project(ParseArgument(points, pointsLen)).dump()); });
}

// RenderHost
int RenderJobActive(void*, int* active, McpSink jobId, McpSink error) {
    return Guarded(error, [&] {
        std::string id;
        *active = RenderHost::ActiveJob(id) ? 1 : 0;
        McpWrite(jobId, id);
    });
}

int RenderJobArm(void*, const char* jobId, size_t jobIdLen, const char* output, size_t outputLen,
                 const char* signalPath, size_t signalPathLen, int framesExpected, McpSink error) {
    return Guarded(error, [&] {
        RenderHost::Arm(std::string(jobId, jobIdLen), std::string(output, outputLen),
                        std::string(signalPath, signalPathLen), framesExpected);
    });
}

int RenderJobCancel(void*, const char* expectedJobId, size_t expectedJobIdLen, int* outcome, int* hadActiveJob,
                    McpSink jobId, int* framesDone, int* framesExpected, McpSink error) {
    return Guarded(error, [&] {
        bool active = false;
        std::string id;
        *outcome = RenderHost::Cancel(std::string(expectedJobId, expectedJobIdLen), active, id, *framesDone,
                                      *framesExpected);
        *hadActiveJob = active ? 1 : 0;
        McpWrite(jobId, id);
    });
}

// UndoRecords
int PutNodeFlagsRestore(void*, INode* node, unsigned before, unsigned after, McpSink error) {
    return Guarded(error, [&] { UndoRecords::PutNodeFlagsRestore(node, before, after); });
}

int PutEnvironmentRestore(void*, Texmap* before, int beforeOn, Texmap* after, int afterOn, McpSink error) {
    return Guarded(error, [&] { UndoRecords::PutEnvironmentRestore(before, beforeOn, after, afterOn); });
}

void* MakePin(void*, ReferenceTarget* target, McpSink error) {
    ReferenceMaker* pin = nullptr;
    Guarded(error, [&] { pin = UndoRecords::MakePin(target); });
    return pin;
}

void DestroyPin(void*, void* pin) {
    try { UndoRecords::DestroyPin(static_cast<ReferenceMaker*>(pin)); } catch (...) {}
}

ReferenceTarget* PinTarget(void*, void* pin) { return UndoRecords::PinTarget(static_cast<ReferenceMaker*>(pin)); }

int IsPin(void*, ReferenceMaker* maker) { return UndoRecords::IsPin(maker) ? 1 : 0; }

}  // namespace

namespace CoreHost {

const McpHostApi* HostApi(MainThreadExecutor* executor) {
    static McpHostApi api = [] {
        McpHostApi table{};
        table.version = kMcpHostApiVersion;
        table.isMainThread = &IsMainThread;
        table.executeSync = &ExecuteSync;
        table.setDirectMode = &SetDirectMode;
        table.getDirectMode = &GetDirectMode;
        table.beginRequest = &BeginRequest;
        table.endRequest = &EndRequest;
        table.throwIfDialogDismissed = &ThrowIfDialogDismissed;
        table.openDialogs = &OpenDialogs;
        table.dialogControl = &DialogControl;
        table.sceneChangesSeq = &SceneChangesSeq;
        table.sceneChangesNote = &SceneChangesNote;
        table.sceneChangesSince = &SceneChangesSince;
        table.sceneChangesReset = &SceneChangesReset;
        table.sceneChangesEpoch = &SceneChangesEpoch;
        table.gdiplusEnsureStarted = &GdiplusEnsureStarted;
        table.agentViewportIsOwned = &AgentViewportIsOwned;
        table.agentViewportIsRequested = &AgentViewportIsRequested;
        table.agentViewportExecute = &AgentViewportExecute;
        table.agentViewportGet = &AgentViewportGet;
        table.agentViewportRedraw = &AgentViewportRedraw;
        table.agentViewportSnapshot = &AgentViewportSnapshot;
        table.agentViewportConfigure = &AgentViewportConfigure;
        table.agentViewportSaveCamera = &AgentViewportSaveCamera;
        table.agentViewportRestoreCamera = &AgentViewportRestoreCamera;
        table.agentViewportProject = &AgentViewportProject;
        table.renderJobActive = &RenderJobActive;
        table.renderJobArm = &RenderJobArm;
        table.renderJobCancel = &RenderJobCancel;
        table.putNodeFlagsRestore = &PutNodeFlagsRestore;
        table.putEnvironmentRestore = &PutEnvironmentRestore;
        table.makePin = &MakePin;
        table.destroyPin = &DestroyPin;
        table.pinTarget = &PinTarget;
        table.isPin = &IsPin;
        return table;
    }();
    // Cores read ctx on any thread; bind it once (CoreHost::Start).
    if (api.ctx != executor) api.ctx = executor;
    return &api;
}

}  // namespace CoreHost
