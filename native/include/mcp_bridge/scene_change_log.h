#pragma once
#include "mcp_bridge/host_api.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <string>
#include <unordered_map>
#include <utility>

// SDK-independent state machine behind SceneChanges (scene_changes.cpp).
//
// Kept is one row per changed node: the edit count at which each kind of change
// last happened to it. One table answers "since N" for every N, so agents share
// it without per-session cursors, asking twice gives the same answer, and a
// long drag is one row rather than an overflowing event log.
namespace SceneChanges {

class ChangeLog {
public:
    // Beyond this many changed nodes (about 20 MB) the rows start over.
    static constexpr size_t kDefaultMaxNodes = 250000;
    static constexpr size_t kDefaultMaxNotes = 64;

    // `first` is the count this session begins with. Beyond those of earlier
    // sessions, it tells a count kept from one of them: Since() cannot answer it.
    explicit ChangeLog(unsigned long long first, size_t maxNodes = kDefaultMaxNodes,
                       size_t maxNotes = kDefaultMaxNotes)
        : maxNodes_(maxNodes), maxNotes_(maxNotes), seq_(first), knownSince_(first) {}

    unsigned long long Seq() const { return seq_; }
    unsigned long long Epoch() const { return epoch_.load(); }

    // Records one polled batch of (node handle -> kMcpChange* bits). Returns
    // true if the rows were kept, false if the batch was empty or overflowed
    // maxNodes_ (in which case rows were forgotten and knownSince_ moved up).
    bool RecordBatch(const std::unordered_map<uint64_t, unsigned>& gathered) {
        if (gathered.empty()) return false;

        ++seq_;
        size_t added = 0;
        for (const auto& [key, kinds] : gathered) {
            (void)kinds;
            if (!nodes_.count(key)) ++added;
        }
        if (nodes_.size() + added > maxNodes_) {
            Forget();
            return false;
        }
        for (const auto& [key, kinds] : gathered) {
            auto& last = nodes_[key];
            for (int kind = 0; kind < kMcpChangeKinds; ++kind)
                if (kinds & (1u << kind)) last[kind] = static_cast<uint32_t>(seq_);
        }
        return true;
    }

    bool HasDeletedName(uint64_t key) const { return deletedNames_.count(key) != 0; }

    void RememberDeletedName(uint64_t key, std::string name) {
        if (deletedNames_.size() >= maxNodes_) deletedNames_.clear();
        deletedNames_[key] = std::move(name);
    }

    // Counts an edit that no node reports, such as another renderer.
    void Note(const std::string& type, const nlohmann::json& details) {
        notes_.push_back({++seq_, {{"type", type}, {"details", details}}});
        if (notes_.size() <= maxNotes_) return;
        knownSince_ = std::max(knownSince_, notes_.front().at);
        notes_.pop_front();
    }

    // {"complete", "nodes": [[handle, kMcpChange* bits, name of a deleted node?], ...],
    //  "notes": [{"type", "details"}, ...]}.
    nlohmann::json Since(unsigned long long since) const {
        nlohmann::json nodes = nlohmann::json::array();
        for (const auto& [key, last] : nodes_) {
            unsigned kinds = 0;
            for (int kind = 0; kind < kMcpChangeKinds; ++kind)
                if (last[kind] > since) kinds |= 1u << kind;
            if (!kinds) continue;
            nlohmann::json row = nlohmann::json::array({static_cast<unsigned long long>(key), kinds});
            const auto name = deletedNames_.find(key);
            if (name != deletedNames_.end()) row.push_back(name->second);
            nodes.push_back(std::move(row));
        }
        nlohmann::json notes = nlohmann::json::array();
        for (const Noted& note : notes_)
            if (note.at > since) notes.push_back(note.entry);
        return {{"complete", since >= knownSince_ && since <= seq_},
                {"nodes", std::move(nodes)},
                {"notes", std::move(notes)}};
    }

    // The scene was replaced: every count handed out before is void.
    void Reset() {
        ++epoch_;
        ++seq_;
        Forget();
    }

private:
    struct Noted {
        unsigned long long at;
        nlohmann::json entry;
    };

    void Forget() {
        nodes_.clear();
        deletedNames_.clear();
        notes_.clear();
        knownSince_ = seq_;
    }

    size_t maxNodes_;
    size_t maxNotes_;
    std::unordered_map<uint64_t, std::array<uint32_t, kMcpChangeKinds>> nodes_;
    std::unordered_map<uint64_t, std::string> deletedNames_;
    std::deque<Noted> notes_;
    unsigned long long seq_;
    unsigned long long knownSince_;  // the oldest count Since() can answer for
    std::atomic<unsigned long long> epoch_{1};
};

}  // namespace SceneChanges
