#pragma once
#include <nlohmann/json.hpp>
#include <cstddef>

// What changed in the scene since an edit count, as scene_delta and a refused
// scene_patch tell an agent. Max's main thread.
namespace SceneReport {

// Every changed node, those with the same changes in one group:
// {"unchanged", "groups": [{"what": ["transform"], "count", "names"}, ...], "other"?}.
// The counts are always whole; `names` has `limit` entries in all, and `next`
// says how to get the rest. {"incomplete", "next"} when `since` cannot be answered.
nlohmann::json Groups(unsigned long long since, size_t limit);

// {"unchanged", "nodes": [{"handle", "name", "what"}, ...], "other"?}, or "incomplete".
nlohmann::json Nodes(unsigned long long since);

}  // namespace SceneReport
