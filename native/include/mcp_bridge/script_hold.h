#pragma once
// The undo step a run_python script runs in (maxmcp.inmax.runner).
//
// Everything the script changes — guarded tool calls, _mx edits and raw pymxs
// edits — is one undo step. The runner marks where each top-level statement
// begins; a statement that raises is rolled back alone, and the ones before it
// stay, committed as that step. Raw edits put
// restore records only while theHold is holding, so the script runs inside an
// open hold, grouped by SuperBegin. Handlers and tool scripts refuse to join an
// open hold (USER_BUSY), so each in-process bridge call the script makes steps
// out of it (Accept merges what was recorded into the super hold) and back in.
//
// Undo, reset and fetch cannot run inside an open step: they close the
// script's step first (committing what it did so far as its own undo entry)
// and open a new one after; a later failure rolls back only that new step.
// So do an import and a merge, whichever way the script runs them. 3ds Max
// records nothing of what a file brings in, so rolling back deletes it.
#include <string>

namespace ScriptHold {

// native:script_hold {"action": "begin" | "mark" | "end" | "status" | "break" |
// "resume", "label": "...", "commit": true, "scope": "statement"}. mark starts
// the next statement's own part of the step. begin refuses with USER_BUSY while any undo
// operation is open or the undo system is suspended; end with commit=false
// rolls the step back, or with scope "statement" the part since the last mark
// alone, committing the rest (kept says whether anything was, committed whether
// a step closed early kept something, imported_removed how many nodes of an
// import were deleted). end also says what the step could not roll back or
// undo: records_lost (records the step made were discarded before it closed:
// a full MAXScript gc(), or the script's own theHold.Cancel()),
// records_lost_earlier (the same in a step committed early) and left_suspended
// (the script left theHold suspended, so its later edits were never recorded).
std::string Handle(const std::string& params);

// A script's undo step is open.
bool Active();

// Repaints every viewport: now, or once at the end of the script that is running.
void Redraw();
// The same, repainting now only what changed, at that time.
void Redraw(int time);

// Around one call the dispatcher runs. Acts only for in-process calls made on
// the main thread while a step is active, and only for the outermost one (a
// handler's own nested dispatch runs inside that handler's hold).
class Step {
public:
    Step(const std::string& session, const std::string& cmdType, const std::string& command);
    ~Step();
    Step(const Step&) = delete;
    Step& operator=(const Step&) = delete;

private:
    bool counted_ = false;
    bool paused_ = false;
    bool broke_ = false;
};

namespace Detail {
// Calls that replace the scene or walk the undo stack: they break the step.
bool BreaksStep(const std::string& cmdType, const std::string& command);
}  // namespace Detail

}  // namespace ScriptHold
