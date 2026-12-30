#pragma once
#include <nlohmann/json.hpp>
#include <string>

// What changed in the scene, for the agents that ask.
//
// 3ds Max gathers the changes itself (its scene event manager in polling mode)
// and hands them over only inside Seq(). While the user works, all that runs here
// is keeping the name of a deleted node; no object is ever evaluated. Gathering
// starts with the first Seq(): before that no agent holds a number to compare.
//
// Kept is one row per changed node: the edit count at which each kind of change
// last happened to it. A row answers "since N" for every N, so agents share it
// without a cursor each, asking twice gives the same answer, and a long drag is
// one row, not a history that overflows.
//
// Max's main thread, except Epoch().
namespace SceneChanges {

void Start();
void Stop();

// The scene's edit count, everything up to this moment included. It moves only
// for edits that stay in the scene: not for a selection, nor for the time slider.
unsigned long long Seq();
// Counts an edit that no node reports, such as another renderer.
void Note(const std::string& type, const nlohmann::json& details);
// {"complete", "nodes": [[handle, kMcpChange* bits, name of a deleted node?], ...],
//  "notes": [{"type", "details"}, ...]}. Not complete: the scene was replaced
// since, more changed than is kept, or `since` is no count of this session.
nlohmann::json Since(unsigned long long since);

// The scene was replaced: every count handed out before is void.
void Reset();
// How often the scene was replaced. Any thread.
unsigned long long Epoch();

}  // namespace SceneChanges
