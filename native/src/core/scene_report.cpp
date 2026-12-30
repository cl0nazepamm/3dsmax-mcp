#include "mcp_bridge/scene_report.h"
#include "mcp_bridge/core_bridge.h"
#include "mcp_bridge/handler_helpers.h"

namespace SceneReport {
namespace {

std::optional<std::string> LookupNodeName(unsigned long long handle) {
    INode* node = HandlerHelpers::FindNodeByHandle(handle);
    if (!node) return std::nullopt;
    return HandlerHelpers::WideToUtf8(node->GetName());
}

}  // namespace

nlohmann::json Groups(unsigned long long since, size_t limit) {
    return FormatGroups(McpHost::SceneChanges::Since(since), since, limit, LookupNodeName);
}

nlohmann::json Nodes(unsigned long long since) {
    return FormatNodes(McpHost::SceneChanges::Since(since), LookupNodeName);
}

}  // namespace SceneReport
