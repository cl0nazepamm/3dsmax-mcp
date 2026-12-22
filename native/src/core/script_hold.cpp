#include "mcp_bridge/script_hold.h"

#include "mcp_bridge/core_bridge.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/quiet_policy.h"

#include <control.h>
#include <algorithm>
#include <functional>
#include <hold.h>
#include <notify.h>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <unordered_set>
#include <vector>

using json = nlohmann::json;

namespace ScriptHold {
namespace {

// The shell's session for in-process calls (python_binding.cpp).
constexpr const char* kInProcessSession = "python-inproc";

// The scene's nodes before a file came in, to tell what it brought.
struct SceneNodes {
    bool taken = false;
    int breaks = 0;  // State::breaks when it was taken
    std::unordered_set<AnimHandle> handles;
};

struct State {
    bool active = false;
    bool open = false;       // our theHold.Begin() is open
    bool superOpen = false;  // our theHold.SuperBegin() is open
    std::wstring label = L"MCP run_python";
    int putBase = 0;         // theHold.GetGlobalPutCount() when the current step opened
    int ownPuts = 0;         // records since then that are the step's own (its canaries)
    int breaks = 0;          // steps committed early by an import, merge, undo, reset or fetch
    bool committed = false;  // one of those kept changes
    // Before the first import or merge of the script, and of its current statement.
    SceneNodes beforeImport, beforeStatementImport;
    // The current statement's own part of the step: a SuperBegin of its own over the
    // step's hold, which stays open beneath it. That matters: closing a part puts its
    // records into the hold open beneath, and with none there 3ds Max drops them, so
    // the kept statements could not be undone (and undoing the empty entry can crash it).
    // SuperBegin sets that hold aside, so Holding() is false to the tools as before.
    bool partOpen = false;
    bool keptChanges = false;  // a finished part, or edits before the first, changed something
    int partBase = 0;        // as putBase and ownPuts, for the part
    int partOwn = 0;
    size_t partCanaries = 0;  // canaries.size() when the part opened
    int depth = 0;           // in-process dispatches in progress
    AnimHandle canary = 0;   // see PutCanary: the open hold's
    AnimHandle baseCanary = 0;  // that of the step's hold, while a part is open over it
    std::vector<AnimHandle> canaries;  // every canary of the current step
    std::vector<AnimHandle> freed;     // canaries of parts taken back: see ClosePart
    bool lost = false;       // the current step lost records it had made
    bool lostEarlier = false;  // a step committed early (breaks) had lost records
    bool unrecorded = false;   // the script left the hold suspended
    bool redraw = false;       // an edit wants the viewports repainted
    // The scene's material list when the current step, and its current statement, began: see DropMaterials.
    std::unordered_set<AnimHandle> stepMaterials, partMaterials;
};

State& S() {
    static State state;
    return state;
}

bool Changed() { return theHold.GetGlobalPutCount() != S().putBase + S().ownPuts; }
bool PartChanged() { return theHold.GetGlobalPutCount() != S().partBase + S().partOwn; }

// A canary for the records of the hold that was just opened. 3ds Max defers
// the delete of an unreferenced object while it is holding, in a record of its
// own, and the object dies when that record is thrown away unrestored. So a
// canary that is gone while its hold is still open says the hold's records were
// discarded: a full MAXScript gc() releases them, and so does a script's own
// theHold.Cancel(). The record is 3ds Max's, so nothing of this DLL stays in
// the undo history (undo_records.h). Holds already accepted into the step are
// not affected by a collection; only the open one needs watching.
void PutCanary() {
    State& s = S();
    s.canary = 0;
    if (!theHold.Holding()) return;
    const int before = theHold.GetGlobalPutCount();
    if (Control* canary = NewDefaultFloatController()) {
        const AnimHandle handle = Animatable::GetHandleByAnim(canary);
        canary->MaybeAutoDelete();
        // Not deferred after all: it is already gone, and there is no canary.
        if (Animatable::GetAnimByHandle(handle)) {
            s.canary = handle;
            s.canaries.push_back(handle);
        }
    }
    s.ownPuts += theHold.GetGlobalPutCount() - before;
    s.partOwn += theHold.GetGlobalPutCount() - before;
}

// A step that is cancelled restores its canaries' deferred deletes, which
// leaves them alive with no owner; a committed step's belong to its undo entry.
// Runs once the step is closed: freed inside a hold, they would only be deferred again.
void FreeCanaries(bool kept) {
    State& s = S();
    if (!kept) s.freed.insert(s.freed.end(), s.canaries.begin(), s.canaries.end());
    for (const AnimHandle handle : s.freed) {
        Animatable* canary = Animatable::GetAnimByHandle(handle);
        if (canary) static_cast<Control*>(canary)->MaybeAutoDelete();
    }
    s.canaries.clear();
    s.freed.clear();
}

// Before a hold is accepted or cancelled: did it keep its records?
void CheckCanary(AnimHandle& canary) {
    if (canary && !Animatable::GetAnimByHandle(canary)) S().lost = true;
    canary = 0;
}

// Close the holds open at this level, leaked ones included.
void CloseHolds(bool commit) {
    for (int guard = 0; theHold.Holding() && guard < 32; ++guard) {
        if (commit) theHold.Accept(S().label.c_str());
        else theHold.Cancel();
    }
}

std::unordered_set<AnimHandle> SceneMaterials() {
    std::unordered_set<AnimHandle> all;
    MtlBaseLib* scene = GetCOREInterface()->GetSceneMtls();
    for (int i = 0; scene && i < scene->Count(); ++i) all.insert(Animatable::GetHandleByAnim((*scene)[i]));
    return all;
}

// 3ds Max lists a material among the scene's when a node gets it and records nothing of that, so one that was
// rolled back would stay in sceneMaterials, to be found by its name in place of the next run's. Runs once the
// step is closed.
void DropMaterials(const std::unordered_set<AnimHandle>& before) {
    MtlBaseLib* scene = GetCOREInterface()->GetSceneMtls();
    std::vector<MtlBase*> added;
    for (int i = 0; scene && i < scene->Count(); ++i) {
        MtlBase* material = (*scene)[i];
        if (!material || before.count(Animatable::GetHandleByAnim(material))) continue;
        bool used = false;
        DependentIterator users(material);
        while (ReferenceMaker* user = users.Next())
            used = used || user->SuperClassID() == BASENODE_CLASS_ID || user->SuperClassID() == MATERIAL_CLASS_ID;
        if (!used) added.push_back(material);
    }
    theHold.Suspend();
    for (MtlBase* material : added) scene->Remove(material);
    theHold.Resume();
}

void OpenStep() {
    State& s = S();
    s.stepMaterials = s.partMaterials = SceneMaterials();
    theHold.SuperBegin();
    s.superOpen = true;
    s.putBase = theHold.GetGlobalPutCount();
    s.ownPuts = 0;
    s.partOpen = false;
    s.keptChanges = false;
    s.baseCanary = 0;
    theHold.Begin();
    s.open = true;
    PutCanary();
}

// End the open part, its own hold closed already: its records go into the step's
// hold, or are taken back. The step's hold is the open one again.
void ClosePart(bool commit) {
    State& s = S();
    if (!s.partOpen) return;
    s.partOpen = false;
    if (commit && PartChanged()) {
        theHold.SuperAccept(s.label.c_str());
        s.keptChanges = true;
    } else {
        theHold.SuperCancel();
        // Restored, so ownerless: freed when the step closes.
        const auto first = s.canaries.begin() + std::min(s.partCanaries, s.canaries.size());
        s.freed.insert(s.freed.end(), first, s.canaries.end());
        s.canaries.erase(first, s.canaries.end());
    }
    s.canary = s.baseCanary;
    s.baseCanary = 0;
    s.open = theHold.Holding() != 0;
}

// Close the hold and the step. commit=false rolls them back; with partOnly it
// takes back the open part alone and commits the parts before it. A step that
// recorded nothing is cancelled, so it leaves no empty undo entry.
bool CloseStep(bool commit, bool partOnly = false) {
    State& s = S();
    // The step opened with the hold not suspended (begin refuses otherwise), so
    // a suspension now is one the script left behind. While it lasts Accept and
    // Cancel do nothing and the step would close without restoring anything.
    for (int guard = 0; theHold.IsSuspended() && guard < 4096; ++guard) {
        theHold.Resume();
        s.unrecorded = true;
    }
    CheckCanary(s.canary);
    CloseHolds(commit);
    // Without a part, all the step holds is the statement that is ending (none was
    // marked, or an undo inside it opened a new step), so partOnly takes back all of it.
    const bool parted = s.partOpen;
    const bool changed = parted ? s.keptChanges || PartChanged() : s.keptChanges || Changed();
    const bool keep = (commit && changed) || (partOnly && parted && s.keptChanges);
    if (parted) {
        ClosePart(commit);
        CheckCanary(s.canary);
        CloseHolds(keep);
    }
    s.open = false;
    bool kept = false;
    if (s.superOpen) {
        if (keep) {
            theHold.SuperAccept(s.label.c_str());
            kept = true;
        } else {
            theHold.SuperCancel();
        }
        s.superOpen = false;
    }
    FreeCanaries(kept);
    return kept;
}

// After a close that threw: a restore object failed inside 3ds Max, which
// leaves its hold suspended, mid-restore and a super level deep, so nothing
// after it would be undoable. Nothing more is restored here. What is still
// open is accepted, the undo history is dropped (its records may point at
// freed objects) and an empty begin/cancel puts the hold's own state back.
void Recover() {
    const State s = S();
    try {
        for (int guard = 0; theHold.IsSuspended() && guard < 32; ++guard) theHold.Resume();
        CloseHolds(true);
        // The part's level, then the step's, whichever of them the failure left open.
        for (int guard = 0; theHold.GetSuperBeginDepth() > 0 && guard < 2; ++guard) {
            theHold.SuperAccept(s.label.c_str());
            CloseHolds(true);
        }
        GetCOREInterface()->FlushUndoBuffer();
        theHold.Begin();
        theHold.Cancel();
    } catch (...) {
    }
}

void Pause() {
    State& s = S();
    if (s.open) CheckCanary(s.canary);
    if (s.open && theHold.Holding()) theHold.Accept(s.label.c_str());
    s.open = false;
}

void Resume() {
    State& s = S();
    if (!s.active) return;
    if (!s.superOpen) {
        OpenStep();
        return;
    }
    if (!theHold.Holding()) {
        theHold.Begin();
        PutCanary();
    }
    s.open = true;
}

// The next statement of the script begins: what ran before it is done. A part
// that recorded nothing goes on as the next one's, so reads cost nothing.
void Mark() {
    State& s = S();
    if (!s.active) return;
    s.beforeStatementImport = SceneNodes{};
    if (!s.superOpen) OpenStep();  // an import closed it, and could not open the next one
    if (s.partOpen && !PartChanged()) return;
    if (s.partOpen) {
        Pause();
        ClosePart(true);
    } else if (Changed()) {
        s.keptChanges = true;
    }
    Resume();  // the step's own hold, when the script closed it
    s.baseCanary = s.canary;
    theHold.SuperBegin();
    s.partOpen = true;
    s.partBase = theHold.GetGlobalPutCount();
    s.partOwn = 0;
    s.partMaterials = SceneMaterials();
    s.partCanaries = s.canaries.size();
    Resume();  // and the part's
}

void Break() {
    State& s = S();
    if (!s.superOpen) return;
    if (CloseStep(true)) s.committed = true;
    ++s.breaks;
    // What the committed step lost says nothing about rolling back the next one.
    s.lostEarlier = s.lostEarlier || s.lost;
    s.lost = false;
}

void Walk(INode* node, const std::function<void(INode*)>& visit) {
    for (int i = 0; i < node->NumberOfChildren(); ++i) {
        visit(node->GetChildNode(i));
        Walk(node->GetChildNode(i), visit);
    }
}

// After an undo, a reset or a fetch the scene is not the one the nodes were taken from.
void ForgetImports() {
    S().beforeImport = SceneNodes{};
    S().beforeStatementImport = SceneNodes{};
}

void Take(SceneNodes& before) {
    if (before.taken) return;
    before.taken = true;
    before.breaks = S().breaks;
    Walk(GetCOREInterface()->GetRootNode(),
         [&](INode* node) { before.handles.insert(Animatable::GetHandleByAnim(node)); });
}

std::vector<AnimHandle> AddedSince(const SceneNodes& before) {
    std::vector<AnimHandle> added;
    if (!before.taken) return added;
    Walk(GetCOREInterface()->GetRootNode(), [&](INode* node) {
        const AnimHandle handle = Animatable::GetHandleByAnim(node);
        if (!before.handles.count(handle)) added.push_back(handle);
    });
    return added;
}

// 3ds Max records nothing of an import or a merge, so taking one back means
// deleting what the scene has now and had not before it. Runs once the step is
// closed. Returns how many nodes went.
int RemoveImported(const SceneNodes& before) {
    const std::vector<AnimHandle> added = AddedSince(before);
    if (added.empty()) return 0;
    for (const AnimHandle handle : added)
        if (INode* node = HandlerHelpers::FindNodeByHandle(handle)) GetCOREInterface()->DeleteNode(node, FALSE);
    // Steps committed since may hold records of these nodes.
    if (S().breaks > before.breaks + 1) GetCOREInterface()->FlushUndoBuffer();
    return int(added.size());
}

// An import or a merge, however the script started it. 3ds Max drops its undo
// history on an import, and an importer that updates nodes of the same names
// frees objects the records before it still point at, so restoring those
// crashes. The step is therefore closed first, as around a reset.
void OnFile(void*, NotifyInfo* info) {
    State& s = S();
    if (!s.active || !info) return;
    try {
        if (info->intcode == NOTIFY_PRE_IMPORT || info->intcode == NOTIFY_FILE_PRE_MERGE) {
            Take(s.beforeImport);
            Take(s.beforeStatementImport);
            // A hold inside a dispatched call, or nested in the script's, is its owner's to close.
            if (theHold.Holding() && (s.depth > 0 || theHold.GetBeginDepth() > 1)) return;
            // Nothing closes while suspended, and MAXScript's importFile suspends
            // before it tells: lift that for the close alone, its owner ends it.
            int suspended = 0;
            for (; theHold.IsSuspended() && suspended < 4096; ++suspended) theHold.Resume();
            Pause();
            Break();
            for (; suspended > 0; --suspended) theHold.Suspend();
        } else if (s.depth == 0 && !theHold.Holding() && !theHold.IsSuspended()) {
            Resume();  // inside a dispatched call, ~Step does this
        }
    } catch (...) {
    }
}

constexpr int kFileNotifications[] = {NOTIFY_PRE_IMPORT, NOTIFY_POST_IMPORT, NOTIFY_IMPORT_FAILED,
                                      NOTIFY_FILE_PRE_MERGE, NOTIFY_FILE_POST_MERGE_PROCESS_FINALIZED};

// Registered while a step is active only: a core with an active step refuses to unload.
void WatchFiles(bool on) {
    for (const int code : kFileNotifications) {
        if (on) RegisterNotification(OnFile, nullptr, code);
        else UnRegisterNotification(OnFile, nullptr, code);
    }
}

[[noreturn]] void Fail(const char* code, const std::string& message) {
    throw std::runtime_error(HandlerHelpers::StructuredErrorPayload(code, message));
}

json Status() {
    const State& s = S();
    return {{"active", s.active}, {"breaks", s.breaks}, {"holding", theHold.Holding() != 0}};
}

}  // namespace

bool Active() { return S().active; }

void Redraw() {
    if (S().active) S().redraw = true;
    else GetCOREInterface()->ForceCompleteRedraw(FALSE);
}

void Redraw(int time) {
    if (S().active) S().redraw = true;
    else GetCOREInterface()->RedrawViews(time);
}

namespace Detail {
bool BreaksStep(const std::string& cmdType, const std::string& command) {
    if (cmdType == "native:undo_last") return true;
    if (cmdType == "native:manage_scene") {
        const json p = json::parse(command, nullptr, false);
        const std::string action = p.is_object() ? p.value("action", "") : "";
        return action == "reset" || action == "fetch";
    }
    return cmdType == "maxscript" && QuietPolicy::MentionsSceneFileCommand(command);
}
}  // namespace Detail

std::string Handle(const std::string& params) {
    if (!HostExecutor::IsMainThread()) Fail("WRONG_THREAD", "script_hold runs on 3ds Max's main thread only");
    const json p = json::parse(params, nullptr, false);
    if (!p.is_object()) Fail("BAD_PARAM", "script_hold takes a JSON object");
    const std::string action = p.value("action", "status");
    State& s = S();
    if (action == "status") return Status().dump();
    if (action == "begin") {
        if (s.active) Fail("USER_BUSY", "a run_python script's undo step is already open");
        if (theHold.Holding() || theHold.GetSuperBeginDepth() > 0)
            Fail("USER_BUSY", "3ds Max has an open undo operation; finish it, then run the script again.");
        // Edits made now would not be recorded, so a failing script could not be rolled back.
        if (theHold.IsSuspended() || theHold.RestoreOrRedoing())
            Fail("USER_BUSY", "3ds Max's undo system is suspended or in the middle of an undo, so the script's "
                              "edits could not be rolled back; let the running operation finish, then run the "
                              "script again.");
        s = State{};
        const std::string label = p.value("label", "");
        if (!label.empty()) s.label = HandlerHelpers::Utf8ToWide(label);
        OpenStep();
        s.active = true;
        WatchFiles(true);
        return Status().dump();
    }
    if (action == "end") {
        if (!s.active) return json({{"active", false}, {"kept", false}, {"breaks", 0}, {"was_active", false}}).dump();
        const bool commit = p.value("commit", true);
        const bool partOnly = !commit && p.value("scope", "") == "statement";
        const int breaks = s.breaks;
        bool kept = false;
        bool failed = false;
        int removed = 0;
        WatchFiles(false);
        try {
            kept = CloseStep(commit, partOnly);
            if (!commit) removed = RemoveImported(partOnly ? s.beforeStatementImport : s.beforeImport);
            if (!commit) DropMaterials(partOnly ? s.partMaterials : s.stepMaterials);
            // What an import brought stays without any record of it.
            if (!commit && !AddedSince(s.beforeImport).empty()) s.committed = true;
        } catch (...) {
            // The step is over either way: left marked open, no script could start again.
            failed = true;
            Recover();
        }
        // What the step could not record or keep: such edits survive a rollback and cannot be undone.
        const bool lost = s.lost, lostEarlier = s.lostEarlier, unrecorded = s.unrecorded, committed = s.committed;
        const bool redraw = s.redraw;
        s = State{};
        if (redraw) Redraw();
        if (failed)
            Fail("UNDO_STEP_FAILED", std::string("3ds Max failed while ") + (commit ? "committing" : "rolling back") +
                 " the script's undo step. Part of what the script changed may remain, and the undo history was "
                 "cleared; inspect the scene before continuing.");
        return json({{"active", false}, {"kept", kept}, {"breaks", breaks}, {"was_active", true},
                     {"committed", committed}, {"imported_removed", removed},
                     {"records_lost", lost}, {"records_lost_earlier", lostEarlier}, {"left_suspended", unrecorded}})
            .dump();
    }
    // _mx steps out around a scene reset or fetch it runs itself.
    if (action == "break") {
        if (s.active) {
            Pause();
            Break();
            ForgetImports();
        }
        return Status().dump();
    }
    if (action == "resume") {
        Resume();
        return Status().dump();
    }
    if (action == "mark") {
        Mark();
        return Status().dump();
    }
    Fail("BAD_PARAM", "script_hold action must be begin, end, mark, status, break or resume");
}

Step::Step(const std::string& session, const std::string& cmdType, const std::string& command) {
    State& s = S();
    if (!s.active || session != kInProcessSession || cmdType == "native:script_hold" ||
        !HostExecutor::IsMainThread())
        return;
    counted_ = true;
    if (s.depth++ > 0) return;
    paused_ = true;
    Pause();
    if (Detail::BreaksStep(cmdType, command)) {
        broke_ = true;
        Break();
        ForgetImports();
    }
}

Step::~Step() {
    if (!counted_) return;
    State& s = S();
    --s.depth;
    if (!paused_) return;
    try {
        Resume();
    } catch (...) {
    }
}

}  // namespace ScriptHold
