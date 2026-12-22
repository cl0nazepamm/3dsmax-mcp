// Scene files: the open scene (info, hold and fetch, reset, save) and other
// files (metadata, search, merge, import, batch import onto a grid).
//
// Nothing here discards unsaved work or waits on a prompt: reset() and fetch()
// check what they would drop and refuse instead of asking, and save() writes
// only the scene's own file. Merges and imports run without dialogs; a failed
// one removes the nodes it added. Paths are str or os.PathLike.
#include "mx_common.h"

// What file_info() gives (FileInfoOf): one report for a path, a list of
// reports for a list of paths.
MX_RESULT_TYPE(FileInfoResult, "dict | list[dict]")
// A field of a search_max_files() hit (SearchMaxFiles): the file's 'path', its
// 'objects' count, or the matching 'names'.
MX_RESULT_TYPE(MaxFileHitField, "str | int | list[str]")

#include <nanobind/eval.h>
#include <nanobind/stl/filesystem.h>
#include <nanobind/stl/map.h>
#include <nanobind/stl/variant.h>

#include <cstdio>
#include <cwctype>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <unordered_set>
#include <variant>

#include <AssetEnumCallback.h>
#include <AssetManagement/AssetUser.h>
#include <maxscript/compiler/thunks.h>
#include <maxscript/foundation/colors.h>
#include <nametab.h>
#include <notify.h>
#if MAX_SDK_VERSION >= 2024
#include <ColorManagement/IColorPipelineMgr.h>
#include <ColorManagement/IModeSettings.h>
#endif

#include "mx_usd_materials.inc"  // kUsdMaterialsPy, from mx/mx_usd_materials.py

namespace mx {
inline namespace MX_ABI_TAG {

namespace fs = std::filesystem;
using json = nlohmann::json;

// ── Text and paths ───────────────────────────────────────────────

static std::string Text(const std::wstring& s) { return WideToUtf8(s.c_str()); }
static std::string PathText(const fs::path& p) { return WideToUtf8(p.c_str()); }

static std::wstring LowerW(std::wstring s) {
    for (wchar_t& c : s) c = (wchar_t)std::towlower(c);
    return s;
}

static std::vector<std::string> Utf8(const std::vector<std::wstring>& names) {
    std::vector<std::string> out;
    for (const std::wstring& name : names) out.push_back(Text(name));
    return out;
}

static fs::path Absolute(const fs::path& p) {
    std::error_code ec;
    fs::path full = fs::absolute(p, ec);
    return ec ? p : full;
}

static fs::path RequireFile(const fs::path& p) {
    const fs::path file = Absolute(p);
    std::error_code ec;
    if (!fs::is_regular_file(file, ec)) throw NotFound("no file '" + PathText(file) + "'");
    return file;
}

static fs::path RequireFolder(const fs::path& p, const char* what) {
    const fs::path folder = Absolute(p);
    std::error_code ec;
    if (!fs::is_directory(folder, ec)) throw NotFound(std::string("no ") + what + " '" + PathText(folder) + "'");
    return folder;
}

// .max files are OLE compound documents.
static bool IsSceneFile(const fs::path& file) {
    static const unsigned char kOleSignature[8] = {0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1};
    unsigned char head[8] = {};
    std::ifstream in(file, std::ios::binary);
    return in.read(reinterpret_cast<char*>(head), sizeof head) && std::memcmp(head, kOleSignature, sizeof head) == 0;
}

static fs::path RequireSceneFile(const fs::path& p) {
    const fs::path file = RequireFile(p);
    if (!IsSceneFile(file)) throw BadParam("'" + PathText(file) + "' is not a 3ds Max scene file");
    return file;
}

using Extensions = std::vector<std::wstring>;

static std::wstring Extension(const fs::path& p) { return LowerW(p.extension().wstring()); }

static bool HasExtension(const fs::path& p, const Extensions& extensions) {
    return std::find(extensions.begin(), extensions.end(), Extension(p)) != extensions.end();
}

// Files under root with one of the extensions, sorted by path ignoring case.
static std::vector<fs::path> Scan(const fs::path& root, bool recursive, const Extensions& extensions) {
    std::vector<fs::path> files;
    auto keep = [&](const fs::directory_entry& entry) {
        std::error_code ec;
        if (entry.is_regular_file(ec) && HasExtension(entry.path(), extensions)) files.push_back(entry.path());
    };
    std::error_code ec;
    const auto options = fs::directory_options::skip_permission_denied;
    if (recursive) {
        for (fs::recursive_directory_iterator it(root, options, ec), end; !ec && it != end; it.increment(ec)) keep(*it);
    } else {
        for (fs::directory_iterator it(root, options, ec), end; !ec && it != end; it.increment(ec)) keep(*it);
    }
    std::sort(files.begin(), files.end(),
              [](const fs::path& a, const fs::path& b) { return LowerW(a.wstring()) < LowerW(b.wstring()); });
    return files;
}

// fnmatch-style wildcards, ignoring case: * any run, ? one character, [abc], [a-z], [!abc].
static bool MatchOne(const std::wstring& pattern, size_t& p, wchar_t c) {
    const wchar_t ch = (wchar_t)std::towlower(c);
    if (pattern[p] == L'?') {
        ++p;
        return true;
    }
    if (pattern[p] == L'[') {
        size_t first = p + 1;
        const bool negate = first < pattern.size() && pattern[first] == L'!';
        if (negate) ++first;
        // A ']' right after the opening bracket is a member, not the end.
        const size_t close = pattern.find(L']', first + 1);
        if (close != std::wstring::npos) {
            bool member = false;
            for (size_t j = first; j < close; ++j) {
                if (j + 2 < close && pattern[j + 1] == L'-') {
                    member = member || (std::towlower(pattern[j]) <= ch && ch <= std::towlower(pattern[j + 2]));
                    j += 2;
                } else {
                    member = member || std::towlower(pattern[j]) == ch;
                }
            }
            p = close + 1;
            return member != negate;
        }
    }
    return (wchar_t)std::towlower(pattern[p++]) == ch;
}

static bool Glob(const std::wstring& name, const std::wstring& pattern) {
    size_t n = 0, p = 0, star = std::wstring::npos, resume = 0;
    while (n < name.size()) {
        if (p < pattern.size() && pattern[p] == L'*') {
            star = p++;
            resume = n;
            continue;
        }
        size_t next = p;
        if (p < pattern.size() && MatchOne(pattern, next, name[n])) {
            p = next;
            ++n;
            continue;
        }
        if (star == std::wstring::npos) return false;
        p = star + 1;
        n = ++resume;
    }
    while (p < pattern.size() && pattern[p] == L'*') ++p;
    return p == pattern.size();
}

// ── Scene nodes ──────────────────────────────────────────────────

static std::unordered_set<AnimHandle> Handles() {
    std::unordered_set<AnimHandle> out;
    for (INode* node : AllNodes()) out.insert(Animatable::GetHandleByAnim(node));
    return out;
}

// Nodes that are not in `before`, in scene order.
static std::vector<Node> NewNodes(const std::unordered_set<AnimHandle>& before) {
    std::vector<Node> out;
    for (INode* node : AllNodes())
        if (!before.count(Animatable::GetHandleByAnim(node))) out.push_back(Wrap(node));
    return out;
}

static void DeleteNodes(const std::vector<Node>& nodes) {
    for (const Node& n : nodes)
        if (INode* node = HandlerHelpers::FindNodeByHandle(n.handle); InScene(node)) GetCOREInterface()->DeleteNode(node, FALSE);
}

// ── The open scene ───────────────────────────────────────────────

static std::wstring SceneFileW() {
    const MCHAR* path = GetCOREInterface()->GetCurFilePath().data();
    return path ? path : L"";
}

static std::string SceneLabel(const std::wstring& file) {
    return file.empty() ? "the untitled scene" : "'" + Text(file) + "'";
}

static std::optional<std::string> SceneFile() {
    RequireMain();
    const std::wstring file = SceneFileW();
    if (file.empty()) return std::nullopt;
    return Text(file);
}

static nb::dict SceneInfo() {
    const json counts = NativeJson("native:manage_scene", {{"action", "info"}});
    const std::optional<std::string> file = SceneFile();
    nb::dict out;
    out["file"] = file ? nb::object(nb::str(file->c_str())) : nb::none();
    out["unsaved"] = IsSaveRequired() != 0;
    out["objects"] = counts.value("objectCount", 0);
    out["faces"] = counts.value("polyCount", 0);
    return out;
}

struct FileStamp {
    ULONGLONG written = 0;
    ULONGLONG size = 0;
    bool operator==(const FileStamp& other) const { return written == other.written && size == other.size; }
    bool operator!=(const FileStamp& other) const { return !(*this == other); }
};

// C++17 forms of starts_with, ends_with, std::erase and std::erase_if: the SDKs before 2027 build as C++17.
template <typename S>
static bool StartsWith(const S& text, const S& prefix) {
    return text.size() >= prefix.size() && text.compare(0, prefix.size(), prefix) == 0;
}

template <typename S>
static bool EndsWith(const S& text, const S& suffix) {
    return text.size() >= suffix.size() && text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

template <typename C, typename P>
static size_t EraseIf(C& items, P&& predicate) {
    const auto kept = std::remove_if(items.begin(), items.end(), std::forward<P>(predicate));
    const size_t erased = size_t(std::distance(kept, items.end()));
    items.erase(kept, items.end());
    return erased;
}

static std::optional<FileStamp> Stamp(const std::wstring& file) {
    WIN32_FILE_ATTRIBUTE_DATA data;
    if (!GetFileAttributesExW(file.c_str(), GetFileExInfoStandard, &data)) return std::nullopt;
    return FileStamp{(ULONGLONG(data.ftLastWriteTime.dwHighDateTime) << 32) | data.ftLastWriteTime.dwLowDateTime,
                     (ULONGLONG(data.nFileSizeHigh) << 32) | data.nFileSizeLow};
}

// What hold() held, so that fetch() restores only that.
struct Held {
    std::wstring file;   // the hold buffer
    FileStamp stamp;     // as hold() left it
    std::wstring scene;  // the scene file open at the time
};

static std::optional<Held>& LastHold() {
    static std::optional<Held> held;
    return held;
}

// The hold buffer a hold writes or a fetch reads, from 3ds Max's file-process
// notifications. Success is judged by the file and by open failures, not by
// the notifications' success flag.
struct HoldFetchWatch {
    std::wstring file;                // the hold buffer, once 3ds Max names it
    std::optional<FileStamp> before;  // the hold buffer before a hold wrote it
    bool finished = false;            // the hold or fetch process ran to its end
    bool openFailed = false;

    HoldFetchWatch() {
        for (Code code : kCodes) RegisterNotification(&Record, this, code);
    }
    ~HoldFetchWatch() { UnRegisterNotification(&Record, this); }
    HoldFetchWatch(const HoldFetchWatch&) = delete;
    HoldFetchWatch& operator=(const HoldFetchWatch&) = delete;

    // NotifyCode and GetNotifyParam came with the 2025 SDK; before it the codes are ints.
#if MAX_SDK_VERSION >= 2025
    using Code = NotifyCode;
#else
    using Code = int;
#endif
    static constexpr Code kCodes[] = {NOTIFY_FILE_PRE_SAVE_PROCESS, NOTIFY_FILE_POST_SAVE_PROCESS,
                                            NOTIFY_FILE_POST_OPEN_PROCESS, NOTIFY_FILE_OPEN_FAILED};

    static void Record(void* self, NotifyInfo* info) {
        auto* watch = static_cast<HoldFetchWatch*>(self);
        if (!info) return;
        if (info->intcode == NOTIFY_FILE_OPEN_FAILED) {
            watch->openFailed = true;
            return;
        }
#if MAX_SDK_VERSION >= 2025
        const NotifyFileProcessParam* process = GetNotifyParam<NOTIFY_FILE_PRE_SAVE_PROCESS,
            NOTIFY_FILE_POST_SAVE_PROCESS, NOTIFY_FILE_POST_OPEN_PROCESS>(info);
#else
        // The three process codes left here all carry a NotifyFileProcessParam.
        const auto* process = static_cast<const NotifyFileProcessParam*>(info->callParam);
#endif
        if (!process || process->iType != FILE_PROCESS_HOLD_FETCH || !process->fname) return;
        watch->file = process->fname;
        if (info->intcode == NOTIFY_FILE_PRE_SAVE_PROCESS) watch->before = Stamp(watch->file);
        else watch->finished = true;
    }
};

static void HoldScene() {
    RequireMain();
    HoldFetchWatch watch;
    GetCOREInterface()->FileHold();
    const std::optional<FileStamp> stamp = watch.file.empty() ? std::nullopt : Stamp(watch.file);
    if (!watch.finished || !stamp || stamp == watch.before) throw MaxError("3ds Max did not write the hold buffer");
    LastHold() = Held{watch.file, *stamp, SceneFileW()};
}

static void FetchScene() {
    RequireMain();
    // Replacing the scene inside an open undo operation would pull the scene
    // out from under whoever owns that operation (SceneReplace).
    SceneReplace replace("fetch()");
    const std::optional<Held>& held = LastHold();
    if (!held)
        throw MaxError("nothing to fetch: fetch() restores only what hold() held in this 3ds Max session; call hold() first");
    if (Stamp(held->file) != held->stamp)
        throw MaxError("the hold buffer changed after hold() (Edit > Hold or another tool held since), so fetch() "
                       "would not restore what hold() held; call hold() again first");
    const std::wstring scene = SceneFileW();
    if (_wcsicmp(scene.c_str(), held->scene.c_str()) != 0)
        throw MaxError("hold() held " + SceneLabel(held->scene) + " but " + SceneLabel(scene) +
                       " is open now; fetch() would replace it");
    HoldFetchWatch watch;
    {
        TempQuietMode quiet;  // Max's fetch confirmation: the checks above stand in for it
        GetCOREInterface()->FileFetch();
    }
    if (!watch.finished || watch.openFailed) throw MaxError("3ds Max did not fetch the hold buffer");
}

static void ResetScene() {
    RequireMain();
    SceneReplace replace("reset()");
    const std::wstring file = SceneFileW();
    if (IsSaveRequired())
        throw MaxError(file.empty()
            ? "the untitled scene has unsaved changes and reset() never discards work; ask the user to save or discard them"
            : "the scene has unsaved changes and reset() never discards work; save() them first, or ask the user");
    if (file.empty() && !AllNodes().empty())
        throw MaxError("the untitled scene holds objects that were never saved and reset() never discards work; "
                       "ask the user to save or discard them");
    GetCOREInterface()->FileReset(TRUE);  // nothing is left to lose, so no prompt
}

static std::string SaveScene() {
    RequireMain();
    const std::wstring file = SceneFileW();
    if (file.empty())
        throw MaxError("the scene is untitled and save() writes only the scene's own file; "
                       "save it once in 3ds Max (File > Save As)");
    if (!GetCOREInterface()->SaveToFile(file.c_str())) throw MaxError("3ds Max could not save '" + Text(file) + "'");
    return Text(file);
}

// ── Other .max files ─────────────────────────────────────────────

// Object names in a .max file, read without merging anything.
static std::vector<std::wstring> ObjectNames(const fs::path& file) {
    NameTab names;
    {
        TempQuietMode quiet;
        GetCOREInterface()->MergeFromFile(file.c_str(), TRUE, FALSE, FALSE, MERGE_LIST_NAMES, &names);
    }
    std::vector<std::wstring> out;
    for (int i = 0; i < names.Count(); ++i)
        if (names[i]) out.emplace_back(names[i]);
    return out;
}

// The bridge's class-directory categories, as snake_case kinds.
static const char* ClassKind(const std::string& category) {
    static const std::map<std::string, const char*> kinds = {
        {"geometry", "geometry"}, {"camera", "camera"}, {"light", "light"}, {"shape", "shape"},
        {"helper", "helper"}, {"material", "material"}, {"texturemap", "texture_map"}, {"modifier", "modifier"},
        {"wsModifier", "spacewarp_modifier"}, {"controller", "controller"},
    };
    const auto it = kinds.find(category);
    return it == kinds.end() ? "other" : it->second;
}

// Plugin classes the file uses, by kind.
static nb::dict FileClasses(const fs::path& file) {
    const json reply = NativeJson("native:inspect_max_file", {{"file_path", PathText(file)}, {"list_classes", true}});
    if (reply.contains("classesError") || !reply.contains("classes") || !reply["classes"].is_object())
        throw MaxError("could not read the class directory of '" + PathText(file) + "'");
    nb::dict out;
    for (auto it = reply["classes"].begin(); it != reply["classes"].end(); ++it)
        out[ClassKind(it.key())] = ToPython(it.value().value("classes", json::array()));
    return out;
}

static nb::dict MetadataReport(const fs::path& file, const json& info) {
    if (info.contains("error")) {
        const json& error = info["error"];
        throw MaxError(PathText(file) + ": " + ((error.is_string)() ? error.get<std::string>() : error.dump()));
    }
    const json meta = info.value("metadata", json::object());
    if (meta.contains("oleError")) throw BadParam("'" + PathText(file) + "' is not a 3ds Max scene file");
    nb::dict out;
    out["path"] = PathText(file);
    out["size"] = meta.value("fileSizeBytes", 0ULL);
    for (const char* key : {"created", "modified", "title", "subject", "author", "comments"})
        if (meta.contains(key)) out[key] = ToPython(meta[key]);
    if (meta.contains("docProperties")) out["properties"] = ToPython(meta["docProperties"]);
    return out;
}

static nb::dict FailedReport(const fs::path& file, const std::string& error) {
    nb::dict out;
    out["path"] = PathText(file);
    out["error"] = error;
    return out;
}

// One report per path, in order; a file that cannot be read reports its 'error'.
static std::vector<nb::dict> FileReports(const std::vector<fs::path>& paths, bool objects, bool classes) {
    std::vector<nb::dict> out(paths.size());
    std::vector<fs::path> files(paths.size());
    json readable = json::array();
    for (size_t i = 0; i < paths.size(); ++i) {
        try {
            files[i] = RequireSceneFile(paths[i]);
            readable.push_back(PathText(files[i]));
        } catch (const MaxError& e) {
            out[i] = FailedReport(Absolute(paths[i]), e.what());
        }
    }
    if (readable.empty()) return out;
    // Metadata of every readable file in one call: the bridge reads them in parallel.
    const json reply = NativeJson("native:batch_file_info", {{"file_paths", readable}, {"list_objects", false}});
    const json infos = reply.value("files", json::array());
    size_t next = 0;
    for (size_t i = 0; i < paths.size(); ++i) {
        if (files[i].empty()) continue;
        const json info = next < infos.size() ? infos[next] : json::object();
        ++next;
        try {
            nb::dict report = MetadataReport(files[i], info);
            if (classes) report["classes"] = FileClasses(files[i]);
            if (objects) report["objects"] = Utf8(ObjectNames(files[i]));
            out[i] = report;
        } catch (const MaxError& e) {
            out[i] = FailedReport(files[i], e.what());
        }
    }
    return out;
}

static FileInfoResult FileInfoOf(const std::variant<fs::path, std::vector<fs::path>>& path, bool objects, bool classes) {
    RequireMain();
    if (const fs::path* one = std::get_if<fs::path>(&path)) {
        const fs::path file = RequireSceneFile(*one);
        nb::dict report = FileReports({file}, objects, classes).front();
        if (report.contains("error")) throw MaxError(nb::cast<std::string>(report["error"]));
        return FileInfoResult{report};
    }
    const auto& paths = std::get<std::vector<fs::path>>(path);
    if (paths.empty()) throw BadParam("file_info() takes a path or a non-empty list of paths");
    nb::list out;
    for (nb::dict& report : FileReports(paths, objects, classes)) out.append(report);
    return FileInfoResult{out};
}

// A file pattern ("*.max") would match no object name.
static void RequireNamePattern(const std::string& pattern) {
    const std::string p = Lower(pattern);
    const bool fileLike = p.find('/') != std::string::npos || p.find('\\') != std::string::npos ||
                          EndsWith<std::string>(p, ".max") || EndsWith<std::string>(p, ".3ds") ||
                          EndsWith<std::string>(p, ".fbx") || EndsWith<std::string>(p, ".obj");
    if (fileLike)
        throw BadParam("pattern matches object names inside the files, not file names: pass '*' for every object, "
                       "or a name pattern such as 'Chair*'");
}

// One dict per file with a match: {path, objects, names}.
using MaxFileHits = nb::typed<nb::list, nb::typed<nb::dict, std::string, MaxFileHitField>>;

static MaxFileHits SearchMaxFiles(const fs::path& folder, const std::string& pattern, bool recursive) {
    RequireMain();
    const fs::path root = RequireFolder(folder, "folder");
    RequireNamePattern(pattern);
    const std::wstring wanted = Utf8ToWide(pattern);
    nb::list out;
    for (const fs::path& file : Scan(root, recursive, {L".max"})) {
        if (!IsSceneFile(file)) continue;
        const std::vector<std::wstring> names = ObjectNames(file);
        std::vector<std::string> matched;
        for (const std::wstring& name : names)
            if (Glob(name, wanted)) matched.push_back(Text(name));
        if (matched.empty()) continue;
        nb::dict hit;
        hit["path"] = PathText(file);
        hit["objects"] = names.size();
        hit["names"] = matched;
        out.append(hit);
    }
    return out;
}

// ── Merge and import ─────────────────────────────────────────────

static int DuplicateAction(const std::string& duplicates) {
    if (duplicates == "rename") return MERGE_DUPS_RENAME;
    if (duplicates == "skip") return MERGE_DUPS_SKIP;
    if (duplicates == "merge") return MERGE_DUPS_MERGE;
    if (duplicates == "delete_old") return MERGE_DUPS_DELOLD;
    throw BadParam("duplicates must be 'rename', 'skip', 'merge' (keep both names) or 'delete_old', not '" +
                   duplicates + "'");
}

static int MaterialAction(const std::string& materials) {
    if (materials == "rename") return MERGE_DUP_MTL_RENAME;
    if (materials == "scene") return MERGE_DUP_MTL_USE_SCENE;
    if (materials == "merged") return MERGE_DUP_MTL_USE_MERGED;
    throw BadParam("materials must be 'rename', 'scene' (use the scene's material of that name) or 'merged' "
                   "(replace the scene's), not '" + materials + "'");
}

// Merge without dialogs, hierarchies kept; a failed merge removes what it added.
static std::vector<Node> MergeNodes(const fs::path& file, const std::vector<std::wstring>& names, int duplicates,
                                    int materials) {
    NameTab list;
    for (const std::wstring& name : names) list.AddName(name.c_str());
    const auto before = Handles();
    int merged = 0;
    {
        TempQuietMode quiet;
        merged = GetCOREInterface()->MergeFromFile(file.c_str(), TRUE, FALSE, FALSE, duplicates,
                                                   names.empty() ? nullptr : &list, materials, MERGE_REPARENT_ALWAYS);
    }
    std::vector<Node> added = NewNodes(before);
    if (!merged) {
        DeleteNodes(added);
        throw MaxError("3ds Max could not merge '" + PathText(file) + "'");
    }
    return added;
}

// Every requested name must be an object of the file before anything merges.
static void RequireObjects(const fs::path& file, const std::vector<std::wstring>& names) {
    const std::vector<std::wstring> inFile = ObjectNames(file);
    std::vector<std::string> missing, quoted;
    for (const std::wstring& name : names) {
        if (std::find(inFile.begin(), inFile.end(), name) != inFile.end()) continue;
        missing.push_back(Text(name));
        quoted.push_back("'" + missing.back() + "'");
    }
    if (missing.empty()) return;
    const std::vector<std::string> available = Utf8(inFile);
    throw NotFound("'" + PathText(file) + "' has no object named " + Join(quoted) + " (names are case-sensitive)." +
                   Suggest(missing.front(), available) +
                   (available.empty() ? std::string(" It has no objects.") : " Its objects: " + Join(available)));
}

using NamesArg = std::variant<std::string, std::vector<std::string>>;

static std::vector<Node> MergeFile(const fs::path& path, const std::optional<NamesArg>& names,
                                   const std::string& duplicates, const std::string& materials) {
    RequireMain();
    const fs::path file = RequireSceneFile(path);
    const int duplicateAction = DuplicateAction(duplicates);
    const int materialAction = MaterialAction(materials);
    std::vector<std::wstring> wanted;
    if (names) {
        if (const std::string* one = std::get_if<std::string>(&*names)) wanted.push_back(Utf8ToWide(*one));
        else for (const std::string& name : std::get<std::vector<std::string>>(*names)) wanted.push_back(Utf8ToWide(name));
        if (wanted.empty()) throw BadParam("names is empty; pass None to merge every object");
        RequireObjects(file, wanted);
    }
    return MergeNodes(file, wanted, duplicateAction, materialAction);
}

// The FBX importer's own default updates the scene's nodes of the same names
// instead of adding the file's. Ours always adds; the user's setting comes back after.
struct FbxAdds {
    std::string was;
    explicit FbxAdds(const fs::path& file) {
        if (Extension(file) != L".fbx") return;
        try {
            was = RunMaxScript("(FBXImporterGetParam \"Mode\") as string");
            RunMaxScript("FBXImporterSetParam \"Mode\" #create; \"\"");
        } catch (const std::exception&) {
            was.clear();
        }
    }
    ~FbxAdds() {
        if (was != "merge" && was != "exmerge") return;
        try {
            RunMaxScript("FBXImporterSetParam \"Mode\" #" + was + "; \"\"");
        } catch (const std::exception&) {
        }
    }
    FbxAdds(const FbxAdds&) = delete;
    FbxAdds& operator=(const FbxAdds&) = delete;
};

// Import with the importer's defaults (or with `importer`); a failed import removes what it added.
static std::vector<Node> ImportNodes(const fs::path& file, Class_ID* importer = nullptr) {
    const FbxAdds adds(file);
    const auto before = Handles();
    const BOOL imported = GetCOREInterface()->ImportFromFile(file.c_str(), TRUE, importer);
    std::vector<Node> added = NewNodes(before);
    if (!imported) {
        DeleteNodes(added);
        throw MaxError("3ds Max could not import '" + PathText(file) +
                       "' (no importer for this file type, or the importer failed)");
    }
    return added;
}

static std::vector<Node> ImportFile(const fs::path& path) {
    RequireMain();
    const fs::path file = RequireFile(path);
    if (Extension(file) == L".max") throw BadParam("'" + PathText(file) + "' is a 3ds Max scene: merge() it instead");
    return ImportNodes(file);
}

// The MaterialX OSL nodes (tiledimage, normalmap, extract, invert) USD for 3ds Max ships for
// this 3ds Max, in any ApplicationPlugins folder; nullopt when it has none.
static std::optional<fs::path> MaterialXOslRoot() {
    const std::wstring plugin = L"USD for 3ds Max " + std::to_wstring(MAX_SDK_VERSION);
    std::error_code ec;
    for (const wchar_t* var : {L"ProgramData", L"APPDATA", L"ProgramFiles"}) {
        wchar_t buffer[MAX_PATH];
        const DWORD n = GetEnvironmentVariableW(var, buffer, MAX_PATH);
        if (n == 0 || n >= MAX_PATH) continue;
        const fs::path root = fs::path(buffer) / L"Autodesk" / L"ApplicationPlugins" / plugin / L"Contents" /
                              L"MaterialX_plugin" / L"Contents" / L"OSL" / L"MaterialX";
        if (fs::is_regular_file(root / L"tiledimage_color3.osl", ec)) return root;
    }
    return std::nullopt;
}

// The USD MaterialX reader (mx/mx_usd_materials.py), loaded into sys.modules once per build
// and registered with the USD importer; a reload unregisters the previous build's reader.
static nb::object UsdMaterials() {
    static const char* kName = "_mx_usd_materials";
    nb::dict modules = nb::borrow<nb::dict>(nb::module_::import_("sys").attr("modules"));
    if (modules.contains(kName)) {
        nb::object loaded = modules[kName];
        if (nb::hasattr(loaded, "BUILD") && nb::cast<std::string>(nb::str(nb::object(loaded.attr("BUILD")))) == MX_BUILD_ID)
            return loaded;
        try {
            loaded.attr("unregister")();
        } catch (const std::exception&) {
        }
    }
    nb::object module = nb::module_::import_("types").attr("ModuleType")(kName);
    nb::dict scope = nb::borrow<nb::dict>(module.attr("__dict__"));
    scope["__builtins__"] = nb::module_::import_("builtins");
    nb::exec(nb::str(kUsdMaterialsPy), scope);
    module.attr("BUILD") = MX_BUILD_ID;
    module.attr("register")();
    if (module.attr("UNAVAILABLE").is_none()) modules[kName] = module;
    return module;
}

// Import a USD file so its MaterialX surfaces (standard_surface, open_pbr_surface) become
// OpenPBR_Material: the importer runs its defaults under the reader's job context. With an OSL
// folder (material_class 'MaterialX') their images are MaterialX OSL nodes, else Bitmaptextures.
// Where the reader cannot run, the plain import runs and a warning says why. Notes on what a
// material could not translate go to warnings as "<material>: <note>".
static std::vector<Node> ImportUsdNodes(const fs::path& file, const std::optional<fs::path>& osl,
                                        std::vector<std::string>& warnings) {
    nb::object usd;
    std::string unavailable;
    try {
        usd = UsdMaterials();
        if (!usd.attr("UNAVAILABLE").is_none()) unavailable = nb::cast<std::string>(usd.attr("UNAVAILABLE"));
    } catch (const std::exception& e) {
        unavailable = std::string("its reader did not load: ") + e.what();
    }
    if (!unavailable.empty()) {
        warnings.push_back("MaterialX surfaces were not converted (" + unavailable + "); the importer's defaults ran");
        return ImportNodes(file);
    }
    const auto before = Handles();
    bool imported = false;
    std::string error;
    try {
        nb::object oslArg = osl ? nb::object(nb::str(PathText(*osl).c_str())) : nb::none();
        imported = nb::cast<bool>(usd.attr("import_file")(PathText(file), oslArg));
    } catch (const std::exception& e) {
        error = e.what();
    }
    std::vector<Node> added = NewNodes(before);
    if (!imported) {
        DeleteNodes(added);
        throw MaxError("the USD importer could not import '" + PathText(file) + "'" + (error.empty() ? "" : ": " + error));
    }
    for (auto [name, notes] : nb::borrow<nb::dict>(usd.attr("REPORT")))
        for (nb::handle note : notes)
            warnings.push_back(nb::cast<std::string>(nb::str(name)) + ": " + nb::cast<std::string>(nb::str(note)));
    return added;
}

// ── Texture channels ─────────────────────────────────────────────
// Which PBR channel a texture file feeds and which material it belongs to,
// from its name alone (the material tools' detection).

static std::vector<std::wstring> Tokens(const std::wstring& text) {
    std::vector<std::wstring> tokens;
    std::wstring current;
    for (wchar_t raw : text) {
        const wchar_t c = (wchar_t)std::towlower(raw);
        if ((c >= L'a' && c <= L'z') || (c >= L'0' && c <= L'9')) {
            current += c;
        } else if (!current.empty()) {
            tokens.push_back(current);
            current.clear();
        }
    }
    if (!current.empty()) tokens.push_back(current);
    return tokens;
}

static std::wstring JoinW(const std::vector<std::wstring>& parts, const std::wstring& separator) {
    std::wstring out;
    for (size_t i = 0; i < parts.size(); ++i) out += (i ? separator : L"") + parts[i];
    return out;
}

struct ChannelAlias {
    std::vector<std::wstring> tokens;
    std::wstring compact;
};

struct ChannelPatterns {
    const char* channel;
    std::vector<ChannelAlias> aliases;
};

// Priority order: on equal scores the earlier channel wins.
static const std::vector<ChannelPatterns>& PbrChannels() {
    static const std::vector<std::pair<const char*, std::vector<const wchar_t*>>> table = {
        {"diffuse", {L"_basecolor", L"_base_color", L"basecolor", L"base color", L"_albedo", L"albedo", L"_diffuse",
                     L"diffuse", L"_diff", L"diff", L"_color", L"color", L"_col", L"col", L"_rgb", L"rgb", L"_clr",
                     L"clr", L"_alb", L"alb", L"_dif", L"dif", L"_d"}},
        {"orm", {L"_occlusionroughnessmetallic", L"occlusion roughness metallic",
                 L"_ambientocclusionroughnessmetallic", L"ambient occlusion roughness metallic", L"_orm", L"orm",
                 L"_arm", L"arm"}},
        {"ao", {L"_ambientocclusion", L"ambient occlusion", L"_ambient_occlusion", L"_occlusion", L"occlusion",
                L"_amb_occ", L"amb occ", L"_ao", L"ao"}},
        {"roughness", {L"_roughness", L"roughness", L"_rough", L"rough", L"_rgh", L"rgh", L"_r"}},
        {"glossiness", {L"_glossiness", L"glossiness", L"_smoothness", L"smoothness", L"_gloss", L"gloss", L"_smooth",
                        L"smooth", L"_gls", L"gls", L"_g"}},
        {"metallic", {L"_metallic", L"metallic", L"_metalness", L"metalness", L"_metal", L"metal", L"_met", L"met",
                      L"_mtl", L"mtl", L"_m"}},
        {"normal", {L"_normalgl", L"normalgl", L"normal gl", L"_normaldx", L"normaldx", L"normal dx", L"_normal",
                    L"normal", L"_norm", L"norm", L"_nrm", L"nrm", L"_nor", L"nor", L"_n"}},
        {"displacement", {L"_displacement", L"displacement", L"_displace", L"displace", L"_height", L"height",
                          L"_depth", L"depth", L"_hght", L"hght", L"_hgt", L"hgt", L"_disp", L"disp", L"_dis", L"dis",
                          L"_h"}},
        {"bump", {L"_bump", L"bump", L"_bmp", L"bmp", L"_b"}},
        {"opacity", {L"_opacity", L"opacity", L"_alpha", L"alpha", L"_alphamasked", L"alphamasked", L"_opa", L"opa",
                     L"_alph", L"alph", L"_o"}},
        {"emission", {L"_emissive", L"emissive", L"_emission", L"emission", L"_emisive", L"emisive", L"_illumination",
                      L"illumination", L"_illum", L"illum", L"_emit", L"emit", L"_light", L"light", L"_emi", L"emi",
                      L"_ill", L"ill", L"_lght", L"lght", L"_e"}},
        {"translucency", {L"_translucency", L"translucency", L"_translucent", L"translucent", L"_transmission",
                          L"transmission", L"_transparency", L"transparency", L"_transparancy", L"transparancy",
                          L"_trans", L"trans", L"_trns", L"trns", L"_t"}},
        {"ior", {L"_ior", L"ior", L"_i"}},
        {"specular", {L"_specular", L"specular", L"_spec", L"spec", L"_spc", L"spc", L"_reflection", L"reflection",
                      L"_reflect", L"reflect", L"_refl", L"refl", L"_ref", L"ref", L"_s"}},
    };
    static const std::vector<ChannelPatterns> compiled = [] {
        std::vector<ChannelPatterns> out;
        for (const auto& [channel, aliases] : table) {
            ChannelPatterns patterns{channel, {}};
            for (const wchar_t* alias : aliases) {
                const std::vector<std::wstring> tokens = Tokens(alias);
                patterns.aliases.push_back({tokens, JoinW(tokens, L"")});
            }
            out.push_back(std::move(patterns));
        }
        return out;
    }();
    return compiled;
}

struct ChannelScore {
    int value = 0;
    std::optional<std::pair<size_t, size_t>> span;  // the alias's tokens in the stem; none for a suffix match
};

static bool IsAnyOf(const std::wstring& token, std::initializer_list<const wchar_t*> words) {
    return std::any_of(words.begin(), words.end(), [&](const wchar_t* word) { return token == word; });
}

static bool IsTrailingNoiseToken(const std::wstring& t) {
    if (IsAnyOf(t, {L"2k", L"4k", L"8k", L"16k", L"1k", L"512", L"1024", L"2048", L"4096", L"8192", L"png", L"jpg",
                    L"jpeg", L"tif", L"tiff", L"exr", L"tga", L"hdr", L"bmp", L"dds", L"tx", L"map", L"tex",
                    L"texture", L"textures", L"lod0", L"lod1", L"lod2", L"lod3", L"udim"}))
        return true;
    // 4-digit UDIM tile number (1001..1999)
    return t.size() == 4 && t[0] == L'1' && std::all_of(t.begin(), t.end(), [](wchar_t c) { return c >= L'0' && c <= L'9'; });
}

// Whole-token matches score by length and a final position; a compact suffix
// ("woodBaseColor") scores lower; single letters match only as a trailing channel token
// (so Unreal-style "T_Wall_Brick" or "M_Chair" prefixes are never misread as channels).
static std::optional<ChannelScore> AliasScore(const std::vector<std::wstring>& tokens, const ChannelAlias& alias) {
    if (tokens.empty() || alias.tokens.empty()) return std::nullopt;
    const size_t count = alias.tokens.size();
    std::optional<ChannelScore> best;
    for (size_t start = 0; start + count <= tokens.size(); ++start) {
        if (!std::equal(alias.tokens.begin(), alias.tokens.end(), tokens.begin() + start)) continue;
        const bool atEnd = start + count == tokens.size();
        const bool single = alias.compact.size() == 1;
        if (single) {
            if (start == 0) continue;
            const bool trailingOnly = std::all_of(tokens.begin() + start + count, tokens.end(), IsTrailingNoiseToken);
            if (!trailingOnly) continue;
        }
        const int penalty = single ? 80 : 0;
        ChannelScore candidate{int(count * 100 + alias.compact.size()) + (atEnd ? 25 : 0) - penalty,
                               std::make_pair(start, start + count)};
        // Prefer higher score; on equal score prefer the rightmost occurrence ("Metal_Box_Metal").
        if (!best || candidate.value > best->value || (candidate.value == best->value && candidate.span > best->span))
            best = candidate;
    }
    if (best) return best;
    const std::wstring stem = JoinW(tokens, L"");
    if (alias.compact.size() >= 4 && EndsWith<std::wstring>(stem, alias.compact)) return ChannelScore{int(alias.compact.size())};
    return std::nullopt;
}

struct TextureChannel {
    std::string channel;
    std::wstring key;  // the material the texture belongs to
};

static std::optional<TextureChannel> DetectChannel(const fs::path& texture) {
    const std::wstring stem = texture.stem().wstring();
    const std::vector<std::wstring> tokens = Tokens(stem);
    const ChannelPatterns* best = nullptr;
    ChannelScore bestScore;
    for (const ChannelPatterns& candidate : PbrChannels()) {
        for (const ChannelAlias& alias : candidate.aliases) {
            const std::optional<ChannelScore> score = AliasScore(tokens, alias);
            if (!score) continue;
            const bool beats = !best || score->value > bestScore.value ||
                               (score->value == bestScore.value && &candidate == best && score->span > bestScore.span);
            if (beats) {
                best = &candidate;
                bestScore = *score;
            }
        }
    }
    if (!best) return std::nullopt;

    std::vector<std::wstring> keyTokens = tokens;
    if (bestScore.span) {
        auto [start, end] = *bestScore.span;
        // A normal map's GL/DX flavour is part of the channel, not of the material name.
        const bool normal = std::strcmp(best->channel, "normal") == 0 || std::strcmp(best->channel, "bump") == 0;
        auto flavour = [](const std::wstring& t) {
            return IsAnyOf(t, {L"gl", L"ogl", L"opengl", L"open", L"dx", L"directx", L"normalmap", L"normalbump"});
        };
        while (normal && end < tokens.size() && flavour(tokens[end])) ++end;
        while (normal && start > 0 && flavour(tokens[start - 1])) --start;
        keyTokens.assign(tokens.begin(), tokens.begin() + start);
        keyTokens.insert(keyTokens.end(), tokens.begin() + end, tokens.end());
    }
    EraseIf(keyTokens, [](const std::wstring& t) {
        return IsAnyOf(t, {L"2k", L"4k", L"8k", L"16k", L"1k", L"512", L"1024", L"2048", L"4096", L"8192", L"png",
                           L"jpg", L"jpeg", L"tif", L"tiff", L"exr", L"tga", L"hdr", L"bmp", L"dds", L"tx", L"map",
                           L"tex", L"texture", L"textures"});
    });
    std::wstring key = JoinW(keyTokens, L"_");
    if (key.empty()) key = LowerW(texture.parent_path().filename().wstring());
    if (key.empty()) key = LowerW(stem);
    return TextureChannel{best->channel, key};
}

static int ResolutionScore(const fs::path& texture) {
    static const std::map<std::wstring, int> scores = {
        {L"16k", 16000}, {L"8192", 8192}, {L"8k", 8000}, {L"4096", 4096}, {L"4k", 4000},
        {L"2048", 2048}, {L"2k", 2000}, {L"1024", 1024}, {L"1k", 1000}, {L"512", 512},
    };
    int best = 0;
    for (const std::wstring& token : Tokens(texture.stem().wstring()))
        if (const auto it = scores.find(token); it != scores.end()) best = std::max(best, it->second);
    return best;
}

// One material's maps by channel, in the order they were found.
struct TextureGroup {
    std::wstring name;
    std::vector<std::pair<std::string, fs::path>> channels;

    // The higher-resolution map wins a channel.
    void Add(const std::string& channel, const fs::path& texture) {
        for (auto& [existing, path] : channels) {
            if (existing != channel) continue;
            if (ResolutionScore(texture) > ResolutionScore(path)) path = texture;
            return;
        }
        channels.emplace_back(channel, texture);
    }
    void Merge(const TextureGroup& other) {
        for (const auto& [channel, path] : other.channels) Add(channel, path);
    }
    const fs::path* Find(const std::string& channel) const {
        for (const auto& [existing, path] : channels)
            if (existing == channel) return &path;
        return nullptr;
    }
    // Sets a channel's map, replacing the one it had.
    void Put(const std::string& channel, const fs::path& texture) {
        for (auto& [existing, path] : channels)
            if (existing == channel) {
                path = texture;
                return;
            }
        channels.emplace_back(channel, texture);
    }
};

// ── Pairing meshes with textures ─────────────────────────────────
// A mesh's key is its stem's tokens ("WoodFloor" -> "wood_floor"), or the
// asset id it shares with its maps: "a1b2c3_LOD0" -> "a1b2c3", or the id that
// ends the name of an asset folder holding a texture folder.

static bool IsAlnumW(const std::wstring& s) {
    return !s.empty() && std::all_of(s.begin(), s.end(), [](wchar_t c) { return std::iswalnum(c) != 0; });
}

static bool IsAsciiAlnum(wchar_t c) { return (c >= L'a' && c <= L'z') || (c >= L'A' && c <= L'Z') || (c >= L'0' && c <= L'9'); }

// "<id>_LOD<n>" with an alphanumeric id of 6 or more characters.
static std::optional<std::wstring> LodAssetId(const std::wstring& stem) {
    const size_t underscore = stem.find(L'_');
    if (underscore == std::wstring::npos || underscore < 6) return std::nullopt;
    if (!std::all_of(stem.begin(), stem.begin() + underscore, IsAsciiAlnum)) return std::nullopt;
    const std::wstring rest = stem.substr(underscore + 1);
    if (rest.size() < 4 || _wcsnicmp(rest.c_str(), L"lod", 3) != 0) return std::nullopt;
    if (!std::all_of(rest.begin() + 3, rest.end(), [](wchar_t c) { return c >= L'0' && c <= L'9'; })) return std::nullopt;
    return LowerW(stem.substr(0, underscore));
}

// The id ending a bundle folder's name: "category label xikkdhjja" or "category_label_xikkdhjja".
static std::optional<std::wstring> FolderAssetId(const std::wstring& folderName) {
    std::wstring name = LowerW(folderName);
    const auto notSpace = [](wchar_t c) { return !std::iswspace(c); };
    name.erase(name.begin(), std::find_if(name.begin(), name.end(), notSpace));
    name.erase(std::find_if(name.rbegin(), name.rend(), notSpace).base(), name.end());
    const bool temporary = name.size() > 3 && StartsWith<std::wstring>(name, L"tmp") &&
        std::all_of(name.begin() + 3, name.end(), [](wchar_t c) { return (c >= L'a' && c <= L'z') || (c >= L'0' && c <= L'9'); });
    if (temporary) return std::nullopt;
    if (name.find(L' ') != std::wstring::npos) {
        // The name is trimmed, so the last word follows its last whitespace.
        const auto lastSpace = std::find_if(name.rbegin(), name.rend(), [](wchar_t c) { return std::iswspace(c) != 0; });
        const std::wstring tail(lastSpace.base(), name.end());
        if (IsAlnumW(tail) && tail.size() >= 6) return tail;
    }
    std::vector<std::wstring> parts;
    for (size_t start = 0; start <= name.size();) {
        const size_t end = std::min(name.find(L'_', start), name.size());
        if (end > start) parts.push_back(name.substr(start, end - start));
        start = end + 1;
    }
    if (parts.size() >= 2 && IsAlnumW(parts.back()) && parts.back().size() >= 6) return parts.back();
    return std::nullopt;
}

static bool IsTextureFolderName(const std::wstring& name) {
    return IsAnyOf(LowerW(name), {L"tex", L"textures", L"maps", L"map", L"materials"});
}

static bool HasTextureFolder(const fs::path& folder) {
    std::error_code ec;
    for (const wchar_t* sub : {L"tex", L"textures", L"maps", L"map", L"materials"})
        if (fs::is_directory(folder / sub, ec)) return true;
    return false;
}

static std::optional<std::wstring> SharedAssetId(const fs::path& mesh) {
    if (auto id = LodAssetId(mesh.stem().wstring())) return id;
    const std::wstring stem = JoinW(Tokens(mesh.stem().wstring()), L"_");
    for (const fs::path& parent : {mesh.parent_path(), mesh.parent_path().parent_path()}) {
        // A mesh named after its folder ("cassette_player/cassette_player_2k.fbx") names the
        // asset itself: the folder's last word is part of that name, not a bundle id.
        const std::wstring folder = JoinW(Tokens(parent.filename().wstring()), L"_");
        if (!folder.empty() && (stem == folder || StartsWith(stem, folder + L"_"))) continue;
        const std::optional<std::wstring> id = FolderAssetId(parent.filename().wstring());
        if (id && HasTextureFolder(parent)) return id;
    }
    return std::nullopt;
}

static std::wstring MeshKey(const fs::path& mesh) {
    if (auto id = SharedAssetId(mesh)) return *id;
    return JoinW(Tokens(mesh.stem().wstring()), L"_");
}

// The material's name: the asset id, the folder of a generic "mesh.fbx", else the stem.
static std::wstring MaterialName(const fs::path& mesh) {
    if (auto id = SharedAssetId(mesh)) return *id;
    const std::wstring stem = mesh.stem().wstring();
    if (IsAnyOf(LowerW(stem), {L"mesh", L"model", L"geo", L"geometry", L"asset", L"low", L"high"}))
        return mesh.parent_path().filename().wstring();
    return stem;
}

// A texture's material key belongs to a mesh key when one extends the other by "_...".
static bool StrictMatch(const std::wstring& mesh, const std::wstring& material) {
    if (mesh.empty() || material.empty()) return false;
    return material == mesh || StartsWith(material, mesh + L"_") || StartsWith(mesh, material + L"_");
}

// Else when one, without underscores and at least 4 long, lies inside the other.
static bool FuzzyMatch(const std::wstring& mesh, const std::wstring& material) {
    if (StrictMatch(mesh, material)) return false;
    std::wstring shorter = mesh, longer = material;
    shorter.erase(std::remove(shorter.begin(), shorter.end(), L'_'), shorter.end());
    longer.erase(std::remove(longer.begin(), longer.end(), L'_'), longer.end());
    if (longer.size() < shorter.size()) std::swap(shorter, longer);
    return shorter.size() >= 4 && longer.find(shorter) != std::wstring::npos;
}

// The folder that owns a mesh: its own, or the one above a texture folder.
static fs::path AssetRoot(const fs::path& mesh) {
    const fs::path parent = mesh.parent_path();
    return IsTextureFolderName(parent.filename().wstring()) ? parent.parent_path() : parent;
}

static bool IsUnder(const fs::path& path, const fs::path& root) {
    auto p = path.begin();
    for (auto r = root.begin(); r != root.end(); ++r, ++p)
        if (p == path.end() || _wcsicmp(r->c_str(), p->c_str()) != 0) return false;
    return true;
}

// A mesh alone in its asset folder takes the maps in that folder, whatever their names.
static std::vector<std::pair<size_t, TextureGroup>> ColocatedGroups(
    const std::vector<fs::path>& meshes, const std::vector<fs::path>& textures,
    const std::vector<std::optional<TextureChannel>>& detected) {
    std::vector<fs::path> roots;
    std::vector<std::vector<size_t>> members;
    for (size_t m = 0; m < meshes.size(); ++m) {
        const fs::path root = AssetRoot(meshes[m]);
        const auto it = std::find_if(roots.begin(), roots.end(),
                                     [&](const fs::path& r) { return _wcsicmp(r.c_str(), root.c_str()) == 0; });
        if (it == roots.end()) {
            roots.push_back(root);
            members.push_back({m});
        } else {
            members[it - roots.begin()].push_back(m);
        }
    }
    std::vector<std::pair<size_t, TextureGroup>> out;
    for (size_t r = 0; r < roots.size(); ++r) {
        if (members[r].size() != 1) continue;
        const size_t m = members[r].front();
        TextureGroup group{MaterialName(meshes[m]), {}};
        for (size_t t = 0; t < textures.size(); ++t)
            if (detected[t] && IsUnder(textures[t], roots[r])) group.Add(detected[t]->channel, textures[t]);
        if (!group.channels.empty()) out.emplace_back(m, std::move(group));
    }
    return out;
}

// One texture group per mesh, or none: each texture goes to the longest mesh
// key it strictly matches (else fuzzily), sole meshes add the maps of their
// asset folder, and meshes with the same key share the first group of that key.
static std::vector<std::optional<TextureGroup>> MatchTextures(const std::vector<fs::path>& meshes,
                                                              const std::vector<fs::path>& textures) {
    std::vector<std::wstring> keys;
    for (const fs::path& mesh : meshes) keys.push_back(MeshKey(mesh));
    std::vector<std::optional<TextureChannel>> detected;
    for (const fs::path& texture : textures) detected.push_back(DetectChannel(texture));

    std::vector<std::optional<TextureGroup>> groups(meshes.size());
    std::vector<size_t> order;  // meshes in the order their groups were made
    auto groupOf = [&](size_t m) -> TextureGroup& {
        if (!groups[m]) {
            groups[m] = TextureGroup{MaterialName(meshes[m]), {}};
            order.push_back(m);
        }
        return *groups[m];
    };
    // Meshes tied for the longest key all take the texture: "Grass_VarA_LOD0", "Grass_VarB_LOD0"
    // and "Grass_VarC_LOD0" share the "Grass" maps.
    for (size_t t = 0; t < textures.size(); ++t) {
        if (!detected[t]) continue;
        std::vector<size_t> strict, fuzzy;
        size_t strictLength = 0, fuzzyLength = 0;
        auto consider = [&](std::vector<size_t>& best, size_t& length, size_t m) {
            if (keys[m].size() > length) {
                best.assign(1, m);
                length = keys[m].size();
            } else if (keys[m].size() == length) {
                best.push_back(m);
            }
        };
        for (size_t m = 0; m < meshes.size(); ++m) {
            if (StrictMatch(keys[m], detected[t]->key)) consider(strict, strictLength, m);
            else if (FuzzyMatch(keys[m], detected[t]->key)) consider(fuzzy, fuzzyLength, m);
        }
        for (size_t m : strict.empty() ? fuzzy : strict) groupOf(m).Add(detected[t]->channel, textures[t]);
    }
    for (auto& [m, group] : ColocatedGroups(meshes, textures, detected)) {
        if (groups[m]) groups[m]->Merge(group);
        else groupOf(m) = std::move(group);
    }

    std::map<std::wstring, TextureGroup> byKey;
    for (size_t m : order) {
        if (groups[m]->channels.empty()) continue;
        if (auto it = byKey.find(keys[m]); it != byKey.end()) it->second.Merge(*groups[m]);
        else byKey.emplace(keys[m], *groups[m]);
    }
    std::vector<std::optional<TextureGroup>> shared(meshes.size());
    for (size_t m = 0; m < meshes.size(); ++m)
        if (const auto it = byKey.find(keys[m]); it != byKey.end()) shared[m] = it->second;
    return shared;
}

// ── smart_import ─────────────────────────────────────────────────
// Imports asset files and gives every material slot the importer authored a
// material of the requested class, built from the texture set that slot
// belongs to. An asset carries several sets (a camera's body, lens and strap;
// a clock and its glass), so a slot is bound by the files it references, then
// by its name, and only when no slot of the file references or names a set by
// the file's own match. Each decision comes back with its reason and the
// Material now in the slot, so a script can check it and change it.

static const Extensions kMeshExtensions = {
    L".max", L".fbx", L".obj", L".3ds", L".dae", L".dwg", L".dxf", L".stl", L".ply", L".abc", L".usd",
    L".usda", L".usdc", L".usdz", L".glb", L".gltf", L".skp", L".ifc", L".step", L".stp", L".iges", L".igs",
};
static const Extensions kUsdExtensions = {L".usd", L".usda", L".usdc", L".usdz"};
static const Extensions kGltfExtensions = {L".gltf", L".glb"};
static const Extensions kImageExtensions = {
    L".png", L".jpg", L".jpeg", L".tif", L".tiff", L".exr", L".tga", L".hdr", L".bmp", L".dds", L".tx",
};

// Whether a "name_LOD<n>" stem is LOD0; none without a LOD suffix.
static std::optional<bool> IsLod0(const std::wstring& stem) {
    size_t digits = stem.size();
    while (digits > 0 && stem[digits - 1] >= L'0' && stem[digits - 1] <= L'9') --digits;
    if (digits == stem.size() || digits < 4 || _wcsnicmp(stem.c_str() + digits - 4, L"_lod", 4) != 0)
        return std::nullopt;
    return std::all_of(stem.begin() + digits, stem.end(), [](wchar_t c) { return c == L'0'; });
}

// Comma-separated globs; blanks and a bare "*" (everything) drop out.
static std::vector<std::wstring> Patterns(const std::string& text) {
    std::vector<std::wstring> out;
    const std::wstring all = Utf8ToWide(text);
    for (size_t start = 0; start <= all.size();) {
        const size_t end = std::min(all.find(L',', start), all.size());
        std::wstring part = all.substr(start, end - start);
        const auto notSpace = [](wchar_t c) { return !std::iswspace(c); };
        part.erase(part.begin(), std::find_if(part.begin(), part.end(), notSpace));
        part.erase(std::find_if(part.rbegin(), part.rend(), notSpace).base(), part.end());
        if (!part.empty() && part != L"*") out.push_back(part);
        start = end + 1;
    }
    return out;
}

static bool MatchesAny(const std::wstring& name, const std::vector<std::wstring>& patterns) {
    return std::any_of(patterns.begin(), patterns.end(), [&](const std::wstring& p) { return Glob(name, p); });
}

// Moves the new top-level nodes so their pivots' average lands on (x, y).
static void PlaceOnGrid(const std::vector<Node>& nodes, double x, double y) {
    std::vector<INode*> roots;
    for (const Node& n : nodes) {
        INode* node = HandlerHelpers::FindNodeByHandle(n.handle);
        if (InScene(node) && node->GetParentNode()->IsRootNode()) roots.push_back(node);
    }
    if (roots.empty()) return;
    const TimeValue t = Now();
    Point3 center(0, 0, 0);
    for (INode* root : roots) center += root->GetNodeTM(t).GetTrans();
    center /= float(roots.size());
    const Point3 shift(float(x) - center.x, float(y) - center.y, 0.0f);
    Matrix3 world;
    world.IdentityMatrix();
    NoAnimate noAnimate;
    for (INode* root : roots) root->Move(t, world, shift, FALSE, TRUE, PIV_NONE, TRUE);
}

static nb::dict AssetEntry(const fs::path& file, const std::string& reason) {
    nb::dict entry;
    entry["path"] = PathText(file);
    entry["name"] = Text(file.stem().wstring());
    if (!reason.empty()) entry["reason"] = reason;
    return entry;
}

static nb::dict MapsDict(const TextureGroup& group) {
    nb::dict out;
    for (const auto& [channel, path] : group.channels) out[channel.c_str()] = PathText(path);
    return out;
}

// Mesh files, filtered by LOD and name; NotFound when none is left.
static std::vector<fs::path> MeshFiles(const fs::path& root, bool recursive, bool lod0, const std::string& include,
                                       const std::string& exclude, size_t& lodSkipped, size_t& filteredOut) {
    std::vector<fs::path> meshes = Scan(root, recursive, kMeshExtensions);
    if (meshes.empty())
        throw NotFound("no mesh files in '" + PathText(root) + "' (.max, .fbx, .obj, .3ds, .dae, .dwg, .dxf, .stl, .ply, "
                       ".abc, .usd*, .glb, .gltf, .skp, .ifc, .step, .stp, .iges, .igs)");
    if (lod0) {
        lodSkipped = EraseIf(meshes, [](const fs::path& p) { return IsLod0(p.stem().wstring()) == false; });
        if (meshes.empty())
            throw NotFound("no mesh files left after lod_filter='lod0' (" + std::to_string(lodSkipped) +
                           " LOD1+ files skipped); pass lod_filter='all'");
    }
    const std::vector<std::wstring> includes = Patterns(include), excludes = Patterns(exclude);
    filteredOut = EraseIf(meshes, [&](const fs::path& p) {
        const std::wstring stem = p.stem().wstring();
        return (!includes.empty() && !MatchesAny(stem, includes)) || MatchesAny(stem, excludes);
    });
    if (meshes.empty())
        throw NotFound("no mesh file stem matches name_pattern='" + include + "' / exclude_pattern='" + exclude + "' (" +
                       std::to_string(filteredOut) + " filtered out)");
    return meshes;
}

// ── Import source ────────────────────────────────────────────────
// A user property ties imported nodes to their file: a file whose nodes are in
// the scene is skipped, whatever they are named now.

static const MCHAR* const kSourceProp = _M("mx_import_source");

static std::wstring SourceKey(const std::wstring& path) {
    std::wstring key = LowerW(fs::path(path).lexically_normal().wstring());
    std::replace(key.begin(), key.end(), L'\\', L'/');
    return key;
}

static size_t NodesFrom(const fs::path& file) {
    const std::wstring wanted = SourceKey(file.wstring());
    size_t count = 0;
    for (INode* node : AllNodes()) {
        MSTR value;
        if (node->GetUserPropString(kSourceProp, value) && SourceKey(value.data()) == wanted) ++count;
    }
    return count;
}

static void TagSource(const std::vector<Node>& nodes, const fs::path& file) {
    const std::wstring path = file.wstring();
    for (const Node& n : nodes)
        if (INode* node = HandlerHelpers::FindNodeByHandle(n.handle); InScene(node))
            node->SetUserPropString(kSourceProp, path.c_str());
}

// Khronos's own glTF importer. 3ds Max 2027 also has Autodesk's build of it
// (KHRglTFImporterImporterPlugin), which authors glTFMaterial; which of the two a
// plain import picks depends on the order they loaded in.
static const char* const kGltfImporter = "KHRglTFImporter";

enum class AssetKind { Scene, Usd, Gltf, Other };

static AssetKind KindOf(const fs::path& file) {
    if (Extension(file) == L".max") return AssetKind::Scene;
    if (HasExtension(file, kUsdExtensions)) return AssetKind::Usd;
    if (HasExtension(file, kGltfExtensions)) return AssetKind::Gltf;
    return AssetKind::Other;
}

// ── What the importer authored ───────────────────────────────────

struct SlotUse {
    INode* node = nullptr;
    int sub = -1;  // a Multi/Sub-Object entry; -1 for the node's own material
};

struct AuthoredSlot {
    Mtl* mtl = nullptr;
    std::string name;
    std::string cls;
    bool multi = false;
    std::vector<std::wstring> files;  // as the material references them
    std::optional<Color> base;
    std::optional<float> roughness, metalness;
    std::vector<SlotUse> uses;
};

// The image files under a material, through its maps and theirs.
class ImageFiles : public AssetEnumCallback {
public:
    std::vector<std::wstring> files;
    void RecordAsset(const MaxSDK::AssetManagement::AssetUser& asset) override {
        if (files.size() >= 64) return;
        try {
            if (asset.GetType() != MaxSDK::AssetManagement::kBitmapAsset) return;
            MSTR full;
            std::wstring path = asset.GetFullFilePath(full) && full.Length() ? full.data() : asset.GetFileName().data();
            if (path.empty()) return;
            const std::wstring key = SourceKey(path);
            if (std::none_of(files.begin(), files.end(), [&](const std::wstring& f) { return SourceKey(f) == key; }))
                files.push_back(path);
        } catch (...) {
        }
    }
};

static std::vector<std::wstring> MaterialFiles(Mtl* mtl) {
    // With FILE_ENUM_CHECK_AWORK1 a map two slots share is listed once; the flags are cleared again after.
    ImageFiles collector;
    ClearAFlagInHierarchy(mtl, A_WORK1);
    try {
        mtl->EnumAuxFiles(collector, FILE_ENUM_ALL | FILE_ENUM_CHECK_AWORK1);
    } catch (...) {
    }
    ClearAFlagInHierarchy(mtl, A_WORK1);
    return collector.files;
}

// Its base colour, roughness and metalness, whatever the class calls them.
static void ReadConstants(Mtl* mtl, AuthoredSlot& slot) {
    ScopedMaxScriptEvaluationContext context;
    MAXScript_TLS* _tls = context.Get_TLS();
    two_value_locals(wrapper, result);
    try {
        vl.wrapper = MAXClass::make_wrapper_for(mtl);
    } catch (...) {
        return;
    }
    // A class without the property throws; the frames are put back after each miss.
    auto get = [&](const wchar_t* name) -> Value* {
        try {
            ScopedSaveCurrentFrames frames(_tls);
            vl.result = vl.wrapper->_get_property(Name::intern(name));
        } catch (...) {
            vl.result = nullptr;
        }
        return vl.result;
    };
    auto number = [](Value* v) { return v && (is_float(v) || is_double(v) || is_integer(v)); };
    for (const wchar_t* name : {L"base_color", L"baseColor", L"basecolor", L"diffuse", L"diffuse_color", L"color"}) {
        Value* v = get(name);
        if (v && is_color(v)) {
            const AColor c = v->to_acolor();
            slot.base = Color(c.r, c.g, c.b);
            break;
        }
    }
    for (const wchar_t* name : {L"specular_roughness", L"roughness", L"baseRoughness", L"refl_roughness"}) {
        Value* v = get(name);
        if (number(v)) {
            slot.roughness = v->to_float();
            break;
        }
    }
    // PhysicalMaterial's roughness_inv and Corona's roughnessMode 1 make the number a glossiness.
    if (slot.roughness) {
        Value* mode = get(L"roughnessMode");
        const bool coronaGloss = number(mode) && mode->to_int() == 1;
        if (coronaGloss || get(L"roughness_inv") == &true_value)
            slot.roughness = 1.0f - *slot.roughness;
    }
    for (const wchar_t* name : {L"base_metalness", L"metalness", L"reflection_metalness", L"metallic"}) {
        Value* v = get(name);
        if (number(v)) {
            slot.metalness = v->to_float();
            break;
        }
    }
}

static AuthoredSlot Describe(Mtl* mtl) {
    AuthoredSlot slot;
    slot.mtl = mtl;
    slot.name = WideToUtf8(mtl->GetName().data());
    slot.cls = HandlerHelpers::MaxScriptVisibleClassName(mtl);
    slot.multi = mtl->IsMultiMtl() != 0;
    if (!slot.multi) {
        slot.files = MaterialFiles(mtl);
        ReadConstants(mtl, slot);
    }
    return slot;
}

// Geometry that renders and has no material; bones and helpers do not count.
static bool IsBareGeometry(INode* node) {
    if (!node->Renderable() || node->GetBoneNodeOnOff()) return false;
    if (Object* base = BaseObject(node); base && base->ClassID() == BONE_OBJ_CLASSID) return false;
    const ObjectState os = node->EvalWorldState(Now());
    return os.obj && os.obj->SuperClassID() == GEOMOBJECT_CLASS_ID;
}

// Every distinct material the new nodes use, sub-materials of a Multi/Sub-Object
// one by one, with where each sits.
static void CollectSlots(const std::vector<Node>& nodes, std::vector<AuthoredSlot>& slots, std::vector<INode*>& bare) {
    auto add = [&](Mtl* mtl, INode* node, int sub) {
        auto it = std::find_if(slots.begin(), slots.end(), [&](const AuthoredSlot& s) { return s.mtl == mtl; });
        if (it == slots.end()) {
            slots.push_back(Describe(mtl));
            it = slots.end() - 1;
        }
        it->uses.push_back({node, sub});
    };
    for (const Node& n : nodes) {
        INode* node = HandlerHelpers::FindNodeByHandle(n.handle);
        if (!InScene(node)) continue;
        Mtl* mtl = node->GetMtl();
        if (!mtl) {
            if (IsBareGeometry(node)) bare.push_back(node);
        } else if (mtl->IsMultiMtl()) {
            for (int i = 0; i < mtl->NumSubMtls(); ++i)
                if (Mtl* sub = mtl->GetSubMtl(i)) add(sub, node, i);
        } else {
            add(mtl, node, -1);
        }
    }
}

// ── Texture sets ─────────────────────────────────────────────────

using TextureSets = std::map<std::wstring, TextureGroup>;

// Sets by exact key: "Camera_01_body_diff_2k" and "Camera_01_lens_body_diff_2k" are two.
static TextureSets SetsOf(const std::vector<fs::path>& textures) {
    TextureSets sets;
    for (const fs::path& texture : textures) {
        const std::optional<TextureChannel> found = DetectChannel(texture);
        if (!found) continue;
        TextureGroup& group = sets[found->key];
        group.name = found->key;
        group.Add(found->channel, texture);
    }
    return sets;
}

static std::wstring NameKey(const std::string& name) { return JoinW(Tokens(Utf8ToWide(name)), L"_"); }

// A mesh's key without resolution and LOD tokens: "Camera_01_2k" -> "camera_01".
static std::wstring AssetKey(const fs::path& mesh) {
    if (auto id = SharedAssetId(mesh)) return *id;
    std::vector<std::wstring> tokens = Tokens(mesh.stem().wstring());
    EraseIf(tokens, [](const std::wstring& t) {
        return IsAnyOf(t, {L"1k", L"2k", L"4k", L"8k", L"16k", L"lod0", L"lod1", L"lod2", L"lod3"});
    });
    return JoinW(tokens, L"_");
}

// A file a material references: as it is, beside the mesh, else a texture of the same
// name in reach (FBX files keep the author's absolute paths).
static std::optional<fs::path> ResolveReference(const std::wstring& text, const fs::path& mesh,
                                                const std::vector<fs::path>& scope) {
    std::error_code ec;
    fs::path path(text);
    if (path.is_relative()) path = mesh.parent_path() / path;
    if (fs::is_regular_file(path, ec)) return Absolute(path);
    const std::wstring name = LowerW(fs::path(text).filename().wstring());
    for (const fs::path& texture : scope)
        if (LowerW(texture.filename().wstring()) == name) return texture;
    return std::nullopt;
}

// ── Binding decisions ────────────────────────────────────────────

enum class Bind { Referenced, Set, FileSet, Glass, Constant, Authored };

static const char* BindName(Bind bind) {
    switch (bind) {
    case Bind::Referenced: return "referenced";
    case Bind::Set: return "set";
    case Bind::FileSet: return "file_set";
    case Bind::Glass: return "glass";
    case Bind::Constant: return "constant";
    case Bind::Authored: return "authored";
    }
    return "?";
}

struct Decision {
    const AuthoredSlot* slot = nullptr;  // none: nodes that had no material
    std::vector<SlotUse> uses;
    Bind bind = Bind::Constant;
    std::optional<std::wstring> set;
    TextureGroup maps;
    bool glass = false;
    std::vector<fs::path> referenced;
    std::string reason;
};

struct AssetPlan {
    fs::path file;
    AssetKind kind = AssetKind::Other;
    std::vector<fs::path> scope;  // the textures its slots may bind to
    bool localScope = false;      // the asset's own folder, not every texture scanned
    TextureSets sets;
    std::optional<TextureGroup> fileSet;
};

// Channels a material may lack while referencing the rest of its set: FBX and OBJ have
// no standard metalness slot, and their importers drop opacity, height, emission and
// often roughness and normal. Base colour is never filled.
static const char* const kFillChannels[] = {"roughness", "metallic", "normal", "opacity", "displacement", "emission"};
// The maps a glass slot keeps; the rest of a set would make it opaque.
static const char* const kGlassChannels[] = {"roughness", "glossiness", "normal", "bump"};

// Glass by name; a lens only as the last word ("Camera_01_lens", not "Camera_01_lens_body"),
// and a glass/windshield token followed by a structural part ("glass_frame", "windshield_wiper")
// stays opaque.
static bool IsGlassName(const std::string& name) {
    const std::vector<std::wstring> tokens = Tokens(Utf8ToWide(name));
    if (tokens.empty()) return false;
    if (IsAnyOf(tokens.back(), {L"lens", L"lenses"})) return true;
    const bool hasGlass = std::any_of(tokens.begin(), tokens.end(), [](const std::wstring& t) {
        return IsAnyOf(t, {L"glass", L"glas", L"windshield", L"windscreen"});
    });
    if (!hasGlass) return false;
    if (IsAnyOf(tokens.back(), {L"frame", L"trim", L"wiper", L"wipers", L"holder", L"rack", L"stand", L"base",
                                L"mount", L"bracket", L"hinge", L"handle", L"rail", L"post", L"sill", L"mullion",
                                L"bezel", L"rim", L"ring", L"body", L"cap", L"lid", L"stopper", L"cork", L"label",
                                L"decal", L"sticker"}))
        return false;
    return true;
}

static bool IsOpenPbrClass(const std::string& cls) {
    const std::string lower = Lower(cls);
    return lower == "openpbr_material" || lower == "openpbrmaterial" || lower == "openpbr_mtl";
}

static TextureGroup GlassMaps(const TextureGroup& maps) {
    TextureGroup kept{maps.name, {}};
    for (const auto& [channel, path] : maps.channels)
        if (std::any_of(std::begin(kGlassChannels), std::end(kGlassChannels), [&](const char* c) { return channel == c; }))
            kept.channels.emplace_back(channel, path);
    return kept;
}

// The longest glob in bindings that matches the material's name.
static std::optional<std::string> BindingFor(const std::string& name, const std::map<std::string, std::string>& bindings) {
    std::optional<std::string> found;
    size_t length = 0;
    for (const auto& [pattern, value] : bindings) {
        if (!Glob(Utf8ToWide(name), Utf8ToWide(pattern)) || (found && pattern.size() <= length)) continue;
        found = value;
        length = pattern.size();
    }
    return found;
}

static std::string KeyText(const std::wstring& key) { return Text(key); }

static std::vector<Decision> Decide(const AssetPlan& plan, const std::vector<AuthoredSlot>& slots,
                                    const std::vector<INode*>& bare, const std::string& targetClass, bool keepAll,
                                    const std::map<std::string, std::string>& bindings,
                                    std::vector<std::string>& warnings) {
    std::vector<Decision> decisions;
    const bool targetIsOpenPbr = IsOpenPbrClass(targetClass);
    auto make = [&](const AuthoredSlot& slot, Bind bind, std::string reason) {
        Decision d;
        d.slot = &slot;
        d.uses = slot.uses;
        d.bind = bind;
        d.reason = std::move(reason);
        return d;
    };
    if (keepAll || plan.kind != AssetKind::Other) {
        const std::string reason = keepAll ? "material_class='keep'"
                                 : plan.kind == AssetKind::Scene ? "a merged .max keeps its own materials"
                                 : plan.kind == AssetKind::Gltf  ? "glTF carries complete PBR materials; the importer built them"
                                                                 : "USD keeps the materials it carries; its MaterialX surfaces are OpenPBR_Material";
        for (const AuthoredSlot& slot : slots) decisions.push_back(make(slot, Bind::Authored, reason));
        return decisions;
    }

    // A set that lacks a base colour takes the one variant of it that has one: "tape" + "tape_orangeblue".
    auto variantBase = [&](const std::string& name, const std::wstring& key, TextureGroup& maps) -> std::string {
        if (maps.Find("diffuse")) return "";
        std::vector<std::wstring> variants;
        for (const auto& [other, group] : plan.sets)
            if (StartsWith(other, key + L"_") && group.Find("diffuse")) variants.push_back(other);
        if (variants.empty()) return "";
        maps.Put("diffuse", *plan.sets.at(variants.front()).Find("diffuse"));
        if (variants.size() > 1) {
            std::vector<std::string> names;
            for (const std::wstring& v : variants) names.push_back(KeyText(v));
            warnings.push_back(name + ": set '" + KeyText(key) + "' has no base colour; took the one of '" +
                               names.front() + "' (of " + Join(names) + "); bindings can pick another");
        }
        return "; base colour from variant set '" + KeyText(variants.front()) + "'";
    };

    bool anyReferences = false;
    std::vector<const AuthoredSlot*> pending;
    for (const AuthoredSlot& slot : slots) {
        if (slot.multi) {
            decisions.push_back(make(slot, Bind::Authored, "a Multi/Sub-Object inside a Multi/Sub-Object is left as it is"));
            warnings.push_back(slot.name + ": a nested Multi/Sub-Object was left as authored");
            continue;
        }
        TextureGroup refs;
        std::vector<fs::path> referenced;
        std::vector<std::string> unclassified;
        std::map<std::wstring, int> keyVotes;
        std::vector<std::string> missing;
        for (const std::wstring& text : slot.files) {
            const std::optional<fs::path> resolved = ResolveReference(text, plan.file, plan.scope);
            if (!resolved) {
                missing.push_back(Text(fs::path(text).filename().wstring()));
                continue;
            }
            referenced.push_back(*resolved);
            if (const std::optional<TextureChannel> found = DetectChannel(*resolved)) {
                ++keyVotes[found->key];
                if (!refs.Find(found->channel)) refs.Put(found->channel, *resolved);
            } else {
                unclassified.push_back(Text(resolved->filename().wstring()));
            }
        }
        std::optional<std::wstring> key;
        int votes = 0;
        for (const auto& [k, n] : keyVotes)
            if (n > votes) {
                key = k;
                votes = n;
            }
        if (!missing.empty())
            warnings.push_back(slot.name + ": references " + std::to_string(missing.size()) +
                               " image file(s) found nowhere (" + Join(missing, 3) + ")");
        if (!refs.channels.empty()) anyReferences = true;
        const bool glass = IsGlassName(slot.name);

        if (const std::optional<std::string> value = BindingFor(slot.name, bindings)) {
            const std::wstring setKey = NameKey(*value);
            const std::string word = Lower(Trim(*value));
            Decision d;
            if (word == "keep") {
                d = make(slot, Bind::Authored, "bindings: keep");
            } else if (word == "constant") {
                d = make(slot, Bind::Constant, "bindings: constant");
            } else if (word == "glass") {
                d = make(slot, Bind::Glass, "bindings: glass");
                d.glass = true;
                d.maps = GlassMaps(refs);
                d.set = key;
            } else if (plan.sets.count(setKey)) {
                d = make(slot, Bind::Set, "bindings: texture set '" + KeyText(setKey) + "'");
                d.set = setKey;
                d.maps = plan.sets.at(setKey);
            } else {
                std::vector<std::string> keys;
                for (const auto& [k, g] : plan.sets) keys.push_back(KeyText(k));
                warnings.push_back("bindings: '" + *value + "' for '" + slot.name +
                                   "' is not keep, glass, constant or a texture set of this file (" +
                                   (keys.empty() ? std::string("it has none") : Join(keys)) + "); decided as usual");
            }
            if (d.slot) {
                d.referenced = referenced;
                decisions.push_back(std::move(d));
                continue;
            }
        }

        if (!refs.channels.empty()) {
            std::vector<std::string> own;
            for (const auto& [channel, path] : refs.channels) own.push_back(channel);
            if (glass) {
                Decision d = make(slot, Bind::Glass, "");
                d.glass = true;
                d.maps = GlassMaps(refs);
                d.set = key;
                d.referenced = referenced;
                std::vector<std::string> kept;
                for (const auto& [channel, path] : d.maps.channels) kept.push_back(channel);
                d.reason = "named glass: transmissive, with its own " +
                           (kept.empty() ? std::string("no") : Join(kept)) + " maps";
                decisions.push_back(std::move(d));
                continue;
            }
            std::vector<std::string> filled;
            // A referenced file outside the scanned folders has no set to fill from.
            const auto set = key ? plan.sets.find(*key) : plan.sets.end();
            if (set != plan.sets.end()) {
                const TextureGroup& group = set->second;
                auto fill = [&](const std::string& c) {
                    refs.Put(c, *group.Find(c));
                    filled.push_back(c);
                };
                // A packed ORM first, when the slot has no roughness or metalness of its own.
                if (!refs.Find("orm") && !refs.Find("roughness") && !refs.Find("metallic") && !refs.Find("glossiness") &&
                    group.Find("orm"))
                    fill("orm");
                for (const char* channel : kFillChannels) {
                    const std::string c = channel;
                    if (refs.Find(c) || !group.Find(c)) continue;
                    if ((c == "roughness" || c == "metallic") && refs.Find("orm")) continue;
                    if (c == "roughness" && refs.Find("glossiness")) continue;
                    fill(c);
                }
                if (!refs.Find("roughness") && !refs.Find("glossiness") && !refs.Find("orm") && group.Find("glossiness"))
                    fill("glossiness");
                if (!refs.Find("bump") && group.Find("bump")) fill("bump");
            }
            Decision d = make(slot, Bind::Referenced, "its own maps (" + Join(own) + ")" +
                                                          (key ? " of set '" + KeyText(*key) + "'" : std::string()));
            if (!filled.empty()) d.reason += "; " + Join(filled) + " added from that set (not carried by the file format)";
            d.set = key;
            refs.name = key ? *key : std::wstring();
            d.maps = refs;
            d.referenced = referenced;
            decisions.push_back(std::move(d));
            continue;
        }
        const std::wstring nameKey = NameKey(slot.name);
        if (glass) {
            Decision d = make(slot, Bind::Glass, "named glass: transmissive");
            d.glass = true;
            if (!nameKey.empty() && plan.sets.count(nameKey)) {
                d.set = nameKey;
                d.maps = GlassMaps(plan.sets.at(nameKey));
                if (!d.maps.channels.empty()) {
                    std::vector<std::string> kept;
                    for (const auto& [channel, path] : d.maps.channels) kept.push_back(channel);
                    d.reason = "named glass: transmissive, with " + Join(kept) + " from set '" + KeyText(nameKey) + "'";
                }
            }
            decisions.push_back(std::move(d));
            continue;
        }
        if (!referenced.empty()) {
            // The importer loaded real image(s) whose filenames have no PBR channel keyword
            // (e.g. "screen_ui.png", "oak_planks.jpg"): keep the authored material rather than
            // replacing it with a flat constant color.
            Decision d = make(slot, Bind::Authored,
                              "references image(s) whose PBR channel could not be read from their names (" +
                                  Join(unclassified, 3) + "); left as authored");
            d.referenced = referenced;
            warnings.push_back(slot.name + ": left as authored because its referenced image(s) (" +
                               Join(unclassified, 3) + ") have no channel suffix; bindings can route a texture set");
            decisions.push_back(std::move(d));
            continue;
        }
        if (!nameKey.empty() && plan.sets.count(nameKey)) {
            Decision d = make(slot, Bind::Set, "");
            d.set = nameKey;
            d.maps = plan.sets.at(nameKey);
            d.reason = "its name matches texture set '" + KeyText(nameKey) + "'" + variantBase(slot.name, nameKey, d.maps);
            decisions.push_back(std::move(d));
            continue;
        }
        pending.push_back(&slot);
    }

    // A name that only shares a prefix with a set counts when nothing in the file references
    // maps: otherwise "Camera_01_lens" would take "camera_01_lens_body", its sibling's set.
    std::vector<const AuthoredSlot*> unbound;
    for (const AuthoredSlot* slot : pending) {
        const std::wstring nameKey = NameKey(slot->name);
        std::vector<std::wstring> candidates;
        for (const auto& [k, g] : plan.sets) {
            const bool claimed = std::any_of(decisions.begin(), decisions.end(), [&](const Decision& d) { return d.set == k; });
            if (!claimed && StrictMatch(nameKey, k)) candidates.push_back(k);
        }
        if (anyReferences || candidates.size() != 1) {
            unbound.push_back(slot);
            continue;
        }
        Decision d = make(*slot, Bind::Set, "");
        d.set = candidates.front();
        d.maps = plan.sets.at(candidates.front());
        d.reason = "its name and texture set '" + KeyText(candidates.front()) + "' share a prefix" +
                   variantBase(slot->name, candidates.front(), d.maps);
        decisions.push_back(std::move(d));
    }

    const bool textured = std::any_of(decisions.begin(), decisions.end(), [](const Decision& d) {
        return d.bind == Bind::Referenced || d.bind == Bind::Set || d.bind == Bind::FileSet;
    });
    if (!unbound.empty() && plan.fileSet && !textured) {
        for (const AuthoredSlot* slot : unbound) {
            Decision d = make(*slot, Bind::FileSet, "the file's own match '" + KeyText(plan.fileSet->name) +
                                                        "': no slot of the file references or names a texture set");
            d.set = plan.fileSet->name;
            d.maps = *plan.fileSet;
            decisions.push_back(std::move(d));
        }
        if (unbound.size() > 1)
            warnings.push_back(std::to_string(unbound.size()) + " slots took the file's one set '" +
                               KeyText(plan.fileSet->name) + "': check they are one material (bindings can route them)");
    } else {
        for (const AuthoredSlot* slot : unbound) {
            const bool already = _stricmp(slot->cls.c_str(), targetClass.c_str()) == 0 ||
                                 (targetIsOpenPbr && IsOpenPbrClass(slot->cls));
            decisions.push_back(already ? make(*slot, Bind::Authored, "no texture set fits; already " + slot->cls)
                                        : make(*slot, Bind::Constant, "no texture set fits: its colour, roughness and "
                                                                      "metalness carried over"));
        }
    }

    if (!bare.empty() && plan.fileSet) {
        Decision d;
        for (INode* node : bare) d.uses.push_back({node, -1});
        d.bind = Bind::FileSet;
        d.set = plan.fileSet->name;
        d.maps = *plan.fileSet;
        d.reason = "nodes without a material took the file's own match '" + KeyText(plan.fileSet->name) + "'";
        decisions.push_back(std::move(d));
    } else if (!bare.empty()) {
        warnings.push_back(std::to_string(bare.size()) + " imported object(s) have no material and no texture set matched");
    }
    return decisions;
}

// ── Building materials ───────────────────────────────────────────

// MaterialX: an OpenPBR_Material whose textures are the MaterialX OSL nodes USD for 3ds Max ships.
enum class Renderer { Keep, OpenPbr, MaterialX, Physical, Arnold, Redshift, VRay, Corona, FStorm, FStormPbr, OctaneStd, OctanePbr, OctaneUniversal };

struct RendererSpec {
    Renderer id;
    const char* label;
    std::vector<const char*> classes;  // the first this 3ds Max has is built
};

static Renderer RendererOf(const std::string& materialClass) {
    const std::string c = Lower(Trim(materialClass));
    auto in = [&](std::initializer_list<const char*> names) {
        return std::any_of(names.begin(), names.end(), [&](const char* n) { return c == n; });
    };
    auto has = [&](const char* part) { return c.find(part) != std::string::npos; };
    if (c == "keep") return Renderer::Keep;
    if (c.empty() || in({"openpbr", "openpbrmaterial", "openpbr_material", "openpbr_mtl"})) return Renderer::OpenPbr;
    if (in({"materialx", "mtlx", "openpbr_materialx", "openpbr_mtlx"})) return Renderer::MaterialX;
    if (in({"fstorm", "fstorm_legacy"})) return Renderer::FStorm;
    if (in({"fstormpbr", "fstorm_pbr"})) return Renderer::FStormPbr;
    if (in({"corona", "corona_physical", "coronaphysicalmtl", "_coronaphysicalmtl"})) return Renderer::Corona;
    if (StartsWith<std::string>(c, "corona") || StartsWith<std::string>(c, "_corona")) return Renderer::Corona;
    if (has("open_pbr_surf") || has("openpbrsurf") ||
        in({"octanepbr", "octane_pbr", "octane_openpbr", "octane_open_pbr"}))
        return Renderer::OctanePbr;
    if (has("universal_material") || in({"octaneuniversal", "octane_universal"})) return Renderer::OctaneUniversal;
    if (has("std_surface") || StartsWith<std::string>(c, "octane")) return Renderer::OctaneStd;
    if (has("physical")) return Renderer::Physical;
    if (has("ai_standard") || in({"arnold", "standard_surface"})) return Renderer::Arnold;
    if (has("redshift") || in({"rs_standard_material", "rsstandardmaterial"})) return Renderer::Redshift;
    if (has("vray") || in({"v-ray", "v_ray_mtl"})) return Renderer::VRay;
    throw BadParam("material_class '" + materialClass + "' is not one smart_import builds: OpenPBR_Material (default), "
                   "MaterialX, PhysicalMaterial, ai_standard_surface, RS_Standard_Material, VRayMtl, CoronaPhysicalMtl, FStorm, "
                   "FStormPBR, Std_Surface_Mtl, Open_PBR_Surf__Mtl, Universal_material, or 'keep' (the importer's own)");
}

static RendererSpec SpecOf(Renderer r) {
    switch (r) {
    case Renderer::Keep: return {r, "the importer's materials", {}};
    case Renderer::OpenPbr: return {r, "OpenPBR", {"OpenPBR_Material", "OpenPBRMaterial", "OpenPBR_Mtl", "PhysicalMaterial"}};
    case Renderer::MaterialX: return {r, "OpenPBR with MaterialX nodes", {"OpenPBR_Material"}};
    case Renderer::Physical: return {r, "Physical Material", {"PhysicalMaterial"}};
    case Renderer::Arnold: return {r, "Arnold", {"ai_standard_surface"}};
    case Renderer::Redshift: return {r, "Redshift", {"RS_Standard_Material"}};
    case Renderer::VRay: return {r, "V-Ray", {"VRayMtl"}};
    // MAXScript's CoronaPhysicalMtl() makes a _CoronaPhysicalMtl.
    case Renderer::Corona: return {r, "Corona", {"CoronaPhysicalMtl", "_CoronaPhysicalMtl"}};
    case Renderer::FStorm: return {r, "FStorm", {"FStorm"}};
    case Renderer::FStormPbr: return {r, "FStorm PBR", {"FStormPBR"}};
    case Renderer::OctaneStd: return {r, "Octane Standard Surface", {"Std_Surface_Mtl"}};
    case Renderer::OctanePbr: return {r, "Octane OpenPBR Surface", {"Open_PBR_Surf__Mtl"}};
    case Renderer::OctaneUniversal: return {r, "Octane Universal", {"Universal_material"}};
    }
    return {r, "?", {}};
}

static bool IsOctane(Renderer r) {
    return r == Renderer::OctaneStd || r == Renderer::OctanePbr || r == Renderer::OctaneUniversal;
}
static bool IsFStorm(Renderer r) { return r == Renderer::FStorm || r == Renderer::FStormPbr; }

// Map slots by channel, each name tried in turn.
static std::vector<std::string> SlotNames(Renderer r, const std::string& channel) {
    using Table = std::map<std::string, std::vector<std::string>>;
    static const Table openPbr = {
        {"diffuse", {"base_color_map"}},
        {"roughness", {"specular_roughness_map", "roughness_map"}},
        {"metallic", {"base_metalness_map", "metalness_map"}},
        // Normals go through a Normal_Bump in bump_map, as Autodesk's OpenPBR <-> UsdPreviewSurface mapping does.
        {"normal", {"bump_map"}}, {"bump", {"bump_map"}},
        {"displacement", {"displacement_map"}},
        {"opacity", {"geometry_opacity_map", "cutout_map"}},
        {"emission", {"emission_color_map", "emit_color_map"}},
        {"specular", {"specular_color_map", "refl_color_map"}},
    };
    // MaterialX's normalmap node gives a world-space normal: OpenPBR's own geometry_normal input,
    // which a renderer ignores while bump_map is set (MAXtoA's maxtoa-materials notes).
    static const Table materialX = {
        {"diffuse", {"base_color_map"}}, {"roughness", {"specular_roughness_map"}}, {"metallic", {"base_metalness_map"}},
        {"normal", {"geometry_normal_map"}}, {"bump", {"bump_map"}}, {"displacement", {"displacement_map"}},
        {"opacity", {"geometry_opacity_map"}}, {"emission", {"emission_color_map"}}, {"specular", {"specular_color_map"}},
    };
    static const Table physical = {
        {"diffuse", {"base_color_map"}}, {"roughness", {"roughness_map"}}, {"metallic", {"metalness_map"}},
        {"normal", {"bump_map"}}, {"bump", {"bump_map"}}, {"displacement", {"displacement_map"}},
        // emit_color_map is the emission colour; emission_map is its weight.
        {"opacity", {"cutout_map"}}, {"emission", {"emit_color_map"}}, {"specular", {"refl_color_map"}},
    };
    static const Table arnold = {
        {"diffuse", {"base_color_shader"}}, {"roughness", {"specular_roughness_shader"}},
        {"metallic", {"metalness_shader"}}, {"normal", {"normal_shader"}}, {"bump", {"normal_shader"}},
        {"opacity", {"opacity_shader"}}, {"emission", {"emission_color_shader"}},
        {"translucency", {"transmission_shader"}}, {"specular", {"specular_color_shader"}},
    };
    static const Table redshift = {
        {"diffuse", {"base_color_map"}}, {"roughness", {"refl_roughness_map"}}, {"metallic", {"metalness_map"}},
        {"normal", {"bump_input"}}, {"bump", {"bump_input"}}, {"displacement", {"displacement_input"}},
        {"opacity", {"opacity_color_map"}}, {"emission", {"emission_color_map"}},
        {"translucency", {"refr_color_map"}}, {"specular", {"refl_color_map"}},
    };
    static const Table vray = {
        {"diffuse", {"texmap_diffuse"}},
        // With brdf_useRoughness on, reflection roughness is texmap_reflectionGlossiness
        // (texmap_roughness is the diffuse Oren-Nayar roughness).
        {"roughness", {"texmap_reflectionGlossiness"}},
        {"metallic", {"texmap_metalness"}}, {"normal", {"texmap_bump"}}, {"bump", {"texmap_bump"}},
        {"displacement", {"texmap_displacement"}}, {"opacity", {"texmap_opacity"}},
        {"emission", {"texmap_self_illumination"}}, {"translucency", {"texmap_translucent"}},
        {"specular", {"texmap_reflection"}},
    };
    static const Table corona = {
        {"diffuse", {"baseTexmap"}}, {"roughness", {"baseRoughnessTexmap"}}, {"metallic", {"metalnessTexmap"}},
        {"normal", {"baseBumpTexmap"}}, {"bump", {"baseBumpTexmap"}}, {"displacement", {"displacementTexmap"}},
        {"opacity", {"opacityTexmap"}}, {"emission", {"selfIllumTexmap"}},
        {"translucency", {"translucencyColorTexmap"}},
    };
    static const Table fstorm = {
        {"diffuse", {"diffuse_tex"}}, {"roughness", {"reflection_glossy_tex"}}, {"normal", {"bump_texture"}},
        {"bump", {"bump_texture"}}, {"opacity", {"opacity_tex"}}, {"emission", {"emission_texture"}},
        {"translucency", {"translucence_tex"}}, {"specular", {"reflection_tex"}},
        {"displacement", {"displacement_texture"}},
    };
    static const Table fstormPbr = {
        {"diffuse", {"color_tex"}}, {"roughness", {"roughness_tex"}}, {"metallic", {"metalness_tex"}},
        {"normal", {"bump_tex"}}, {"bump", {"bump_tex"}}, {"opacity", {"opacity_tex"}},
        {"emission", {"emission_texture"}}, {"translucency", {"translucence_texture"}},
        {"specular", {"reflection_texture"}}, {"displacement", {"displacement_texture"}},
    };
    static const Table octaneStd = {
        {"diffuse", {"baseColor_tex", "albedo_tex"}}, {"roughness", {"roughness_tex"}}, {"metallic", {"metallic_tex"}},
        {"normal", {"normal_tex"}}, {"bump", {"bump_tex"}}, {"displacement", {"displacement"}},
        {"opacity", {"opacity_tex"}}, {"emission", {"emissionColor_tex", "emission"}},
        {"translucency", {"transmissionColor_tex", "transmission_tex"}}, {"specular", {"specularColor_tex", "specular_tex"}},
    };
    static const Table octaneUniversal = {
        {"diffuse", {"albedo_tex"}}, {"roughness", {"roughness_tex"}}, {"metallic", {"metallic_tex"}},
        {"normal", {"normal_tex"}}, {"bump", {"bump_tex"}}, {"displacement", {"displacement"}},
        {"opacity", {"opacity_tex"}}, {"emission", {"emission"}}, {"translucency", {"transmission_tex"}},
        {"specular", {"specular_tex"}},
    };
    const Table* table = nullptr;
    switch (r) {
    case Renderer::OpenPbr: table = &openPbr; break;
    case Renderer::MaterialX: table = &materialX; break;
    case Renderer::Physical: table = &physical; break;
    case Renderer::Arnold: table = &arnold; break;
    case Renderer::Redshift: table = &redshift; break;
    case Renderer::VRay: table = &vray; break;
    case Renderer::Corona: table = &corona; break;
    case Renderer::FStorm: table = &fstorm; break;
    case Renderer::FStormPbr: table = &fstormPbr; break;
    case Renderer::OctaneStd: case Renderer::OctanePbr: table = &octaneStd; break;
    case Renderer::OctaneUniversal: table = &octaneUniversal; break;
    default: return {};
    }
    const auto it = table->find(channel);
    return it == table->end() ? std::vector<std::string>{} : it->second;
}

// Constant properties: base colour, roughness, metalness and what makes glass, first that exists wins.
static std::vector<std::string> ConstantNames(Renderer r, const std::string& what) {
    switch (r) {
    case Renderer::OpenPbr: case Renderer::MaterialX:
        if (what == "base_color") return {"base_color"};
        if (what == "roughness") return {"specular_roughness", "roughness"};
        if (what == "metalness") return {"base_metalness", "metalness"};
        if (what == "glass") return {"transmission_weight", "transparency"};
        break;
    case Renderer::Physical:
        if (what == "base_color") return {"base_color"};
        if (what == "roughness") return {"roughness"};
        if (what == "metalness") return {"metalness"};
        if (what == "glass") return {"transparency"};
        break;
    case Renderer::Arnold:
        if (what == "base_color") return {"base_color"};
        if (what == "roughness") return {"specular_roughness"};
        if (what == "metalness") return {"metalness"};
        if (what == "glass") return {"transmission"};
        break;
    case Renderer::Redshift:
        if (what == "base_color") return {"base_color"};
        if (what == "roughness") return {"refl_roughness"};
        if (what == "metalness") return {"metalness"};
        if (what == "glass") return {"refr_weight"};
        break;
    case Renderer::VRay:  // brdf_useRoughness is on, so reflection_glossiness reads as roughness
        if (what == "base_color") return {"diffuse"};
        if (what == "roughness") return {"reflection_glossiness"};
        if (what == "metalness") return {"reflection_metalness"};
        break;
    case Renderer::Corona:
        if (what == "base_color") return {"baseColor"};
        if (what == "roughness") return {"baseRoughness"};
        if (what == "glass") return {"refractionAmount"};
        break;
    case Renderer::FStorm:
        if (what == "base_color") return {"diffuse"};
        break;
    case Renderer::FStormPbr:
        if (what == "base_color") return {"color"};
        if (what == "roughness") return {"roughness"};
        if (what == "metalness") return {"metalness"};
        break;
    case Renderer::OctaneStd: case Renderer::OctanePbr:
        if (what == "base_color") return {"baseColor", "albedo"};
        if (what == "roughness") return {"roughness"};
        if (what == "metalness") return {"metallic"};
        break;
    case Renderer::OctaneUniversal:
        if (what == "base_color") return {"albedo"};
        if (what == "roughness") return {"roughness"};
        if (what == "metalness") return {"metallic"};
        break;
    default: break;
    }
    return {};
}

static bool IsColorChannel(const std::string& channel) {
    return channel == "diffuse" || channel == "specular" || channel == "emission";
}

static ReferenceTarget* NewInstance(SClass_ID super, const char* cls, const std::string& name) {
    ClassDesc* cd = FindClass(cls, {super});
    if (!cd) throw NotFound(std::string("no class ") + cls + " in this 3ds Max");
    auto* created = static_cast<Animatable*>(GetCOREInterface()->CreateInstance(super, cd->ClassID()));
    if (!created || created->SuperClassID() != super) {
        FreeUnused(created);
        throw MaxError(std::string("3ds Max could not create ") + WithArticle(cls));
    }
    auto* base = static_cast<MtlBase*>(created);
    base->SetName(MSTR(Utf8ToWide(name).c_str()));
    return base;
}

static bool IsLinearImage(const fs::path& file) {
    const std::wstring ext = Extension(file);
    return ext == L".exr" || ext == L".hdr";
}

// A Bitmaptexture that reads colour maps with the input colour policy and data maps raw.
// A plain Bitmaptexture of an 8-bit file loads as sRGB with gamma 2.2 (measured on 3ds
// Max 2027), which bends normals and shifts roughness and metalness. This is the same
// openBitmap call MAXScript makes: under OCIO with the configured data space (or Raw), else gamma 1.0.
static Texmap* PbrBitmap(const fs::path& file, bool raw) {
    bool ocio = false;
#if MAX_SDK_VERSION >= 2024
    using MaxSDK::ColorManagement::ColorPipelineMode;
    if (auto* pipeline = MaxSDK::ColorManagement::IColorPipelineMgr::GetInstance()) {
        const ColorPipelineMode mode = pipeline->GetColorPipelineMode();
        // Every mode past these two is an OCIO one (kOCIO_ENVVAR arrived after 2024).
        ocio = mode != ColorPipelineMode::kUNMANAGED && mode != ColorPipelineMode::kGAMMA;
    }
#endif
    ScopedMaxScriptEvaluationContext context;
    five_value_locals(path, space, bmp, status, tex);
    vl.path = new String(file.wstring().c_str());
    if (raw && ocio) {
        std::vector<std::wstring> candidates;
        // Prefer the active OCIO config's configured data space (e.g. "Raw", "Non-Color", "Utility - Raw").
        try {
            ScopedSaveCurrentFrames frames(context.Get_TLS());
            Value* mgr = globals->get(Name::intern(_M("ColorPipelineMgr")));
            while (mgr && (is_globalthunk(mgr) || is_constglobalthunk(mgr))) mgr = static_cast<GlobalThunk*>(mgr)->cell;
            if (mgr) {
                vl.space = mgr->_get_property(Name::intern(_M("DataColorSpace")));
                if (vl.space && is_string(vl.space)) {
                    const std::wstring configured = vl.space->to_string();
                    if (!configured.empty()) candidates.push_back(configured);
                }
            }
        } catch (...) {
        }
        for (const wchar_t* fallback : {L"Raw", L"Utility - Raw", L"raw"})
            if (std::find(candidates.begin(), candidates.end(), fallback) == candidates.end())
                candidates.emplace_back(fallback);
        for (const std::wstring& name : candidates) {
            vl.space = new String(name.c_str());
            Value* args[] = {vl.path, &keyarg_marker, Name::intern(_M("colorSpace")), vl.space};
            try {
                ScopedSaveCurrentFrames frames(context.Get_TLS());
                vl.bmp = MxsCall(_M("openBitmap"), args, 4);
                vl.status = vl.bmp && vl.bmp != &undefined ? vl.bmp->_get_property(Name::intern(_M("colorSpaceStatus")))
                                                           : nullptr;
            } catch (...) {
                vl.bmp = nullptr;
                vl.status = nullptr;
            }
            if (vl.status == Name::intern(_M("normal"))) break;
            vl.bmp = nullptr;
        }
        if (!vl.bmp) throw MaxError("this OCIO configuration has no Raw colour space to read '" + PathText(file) + "' as data");
    } else if (raw) {
        vl.status = Float::intern(1.0f);  // rooted while openBitmap runs
        Value* args[] = {vl.path, &keyarg_marker, Name::intern(_M("gamma")), vl.status};
        vl.bmp = MxsCall(_M("openBitmap"), args, 4);
    } else {
        Value* args[] = {vl.path};
        vl.bmp = MxsCall(_M("openBitmap"), args, 1);
    }
    if (!vl.bmp || vl.bmp == &undefined) throw MaxError("3ds Max could not read '" + PathText(file) + "'");
    vl.space = new String(file.stem().wstring().c_str());
    Value* args[] = {&keyarg_marker, Name::intern(_M("name")), vl.space, Name::intern(_M("bitmap")), vl.bmp};
    vl.tex = MxsCall(_M("Bitmaptexture"), args, 5);
    Texmap* tex = vl.tex ? vl.tex->to_texmap() : nullptr;
    if (!tex) throw MaxError("3ds Max could not make a Bitmaptexture of '" + PathText(file) + "'");
    return tex;
}

// One material built from a decision.
class MaterialBuild {
public:
    MaterialBuild(Renderer r, bool displacement) : r_(r), displacement_(displacement), t_(Now()) {}

    Mtl* mtl = nullptr;
    std::string cls;
    std::vector<std::string> wired, skipped, constants;

    void Build(const Decision& d, const std::string& name) {
        NoAnimate noAnimate;  // a new material takes values, not keys, with Auto Key on
        for (const char* candidate : SpecOf(r_).classes) {
            if (!FindClass(candidate, {MATERIAL_CLASS_ID})) continue;
            mtl = static_cast<Mtl*>(NewInstance(MATERIAL_CLASS_ID, candidate, name));
            cls = HandlerHelpers::MaxScriptVisibleClassName(mtl);
            break;
        }
        if (!mtl) throw NotFound(std::string(SpecOf(r_).label) + " is not installed in this 3ds Max");
        try {
            Setup();
            Maps(d.maps);
            Constants(d);
        } catch (...) {
            FreeUnwired();
            mtl->DeleteMe();
            mtl = nullptr;
            throw;
        }
        FreeUnwired();
    }

private:
    Renderer r_;
    bool displacement_;
    TimeValue t_;
    std::optional<fs::path> osl_;  // MaterialXOslRoot(), found on first use
    std::vector<Texmap*> created_;  // in creation order: a map is made after the maps it references

    // Maps made and not wired anywhere. In creation order, so freeing one (and with it the
    // maps only it referenced) never reaches a map visited later; wired ones are kept.
    void FreeUnwired() {
        for (Texmap* tex : created_) FreeUnused(tex);
        created_.clear();
    }

    bool Set(Animatable* owner, const std::string& name, nb::handle value) {
        try {
            SetParam(owner, name, value, t_);
            return true;
        } catch (...) {
            return false;
        }
    }
    void Require(Animatable* owner, const std::string& name, nb::handle value) {
        if (!Set(owner, name, value))
            throw MaxError("could not set " + HandlerHelpers::MaxScriptVisibleClassName(owner) + "." + name);
    }
    std::optional<std::string> SetFirst(Animatable* owner, const std::vector<std::string>& names, nb::handle value) {
        for (const std::string& name : names)
            if (Set(owner, name, value)) return name;
        return std::nullopt;
    }
    static nb::object Ref(ReferenceTarget* target) { return RefToPython(target); }

    Texmap* Map(const char* cls, const std::string& name) {
        Texmap* tex = static_cast<Texmap*>(NewInstance(TEXMAP_CLASS_ID, cls, name));
        created_.push_back(tex);
        return tex;
    }

    // An OSLMap running one of USD for 3ds Max's MaterialX OSL nodes.
    Texmap* Osl(const char* shader, const std::string& name) {
        if (!osl_) osl_ = MaterialXOslRoot();
        if (!osl_) throw NotFound("USD for 3ds Max's MaterialX OSL nodes are not installed");
        const fs::path file = *osl_ / shader;
        std::error_code ec;
        if (!fs::is_regular_file(file, ec)) throw NotFound("USD for 3ds Max's MaterialX OSL folder has no " + std::string(shader));
        Texmap* tex = Map("OSLMap", name);
        Require(tex, "OSLPath", nb::str(PathText(file).c_str()));
        Set(tex, "OSLAutoUpdate", nb::bool_(true));
        return tex;
    }

    void Setup() {
        if (r_ == Renderer::Corona) Set(mtl, "roughnessMode", nb::int_(0));
        if (r_ == Renderer::VRay) Set(mtl, "brdf_useRoughness", nb::bool_(true));
        // A white specular/reflection colour: the metalness workflow's Fresnel does the rest.
        SetFirst(mtl, {"specular_color", "specularColor", "refl_color", "reflection"}, nb::make_tuple(1.0, 1.0, 1.0));
    }

    // The renderer's image node; colour maps use the input colour policy, data maps are raw.
    Texmap* Image(const std::string& channel, const fs::path& file, bool normalData = false) {
        const bool raw = !IsColorChannel(channel);
        const bool linear = raw || IsLinearImage(file);
        const std::string name = Text(file.stem().wstring());
        const nb::str path(PathText(file).c_str());
        if (r_ == Renderer::Arnold) {
            Texmap* tex = Map("ai_image", name);
            Require(tex, "filename", path);
            Set(tex, "color_space", nb::str(linear ? "Raw" : "sRGB"));
            return tex;
        }
        if (IsOctane(r_)) {
            // Octane's default colour space; other names fall through to an OCIO lookup.
            Texmap* tex = Map("Image_MTX", name);
            Require(tex, "filename", path);
            return tex;
        }
        if (IsFStorm(r_)) {
            Texmap* tex = Map("FStormBitmap", name);
            Require(tex, "input_gamma", nb::bool_(!linear));
            Set(tex, "gamma", nb::float_(1.0));
            Require(tex, "normal_map", nb::bool_(normalData));
            Require(tex, "filename", path);
            return tex;
        }
        if (r_ == Renderer::MaterialX) {
            // The node passes file_colorspace to OSL's texture(): "sRGB" decodes an 8/16-bit colour
            // image and "Raw" reads data or linear EXR/HDR. MaterialX's own names (srgb_texture) read
            // raw in 3ds Max 2027.
            Texmap* tex = Osl(channel == "normal" ? "tiledimage_vector3.osl"
                              : raw && channel != "orm" ? "tiledimage_float.osl"
                                                        : "tiledimage_color3.osl",
                              name);
            Require(tex, "file", path);
            Require(tex, "file_colorspace", nb::str(linear ? "Raw" : "sRGB"));
            if (channel == "normal") Set(tex, "default1", nb::make_tuple(0.5, 0.5, 1.0));
            return tex;
        }
        Texmap* tex = PbrBitmap(file, raw);
        created_.push_back(tex);
        return tex;
    }

    bool Wire(const std::string& channel, Texmap* tex, const std::string& label) {
        const std::vector<std::string> names = SlotNames(r_, channel);
        const std::optional<std::string> slot = SetFirst(mtl, names, Ref(tex));
        if (!slot) {
            skipped.push_back(label + "(no slot)");
            return false;
        }
        if (r_ == Renderer::Corona) {
            Set(mtl, *slot + "On", nb::bool_(true));
        } else if (IsFStorm(r_)) {
            const std::string enable = *slot == "translucence_texture" ? "translucence_tex_on" : *slot + "_on";
            Set(mtl, enable, nb::bool_(true));
        } else {
            Set(mtl, *slot + "_on", nb::bool_(true));
            Set(mtl, *slot + "_enable", nb::bool_(true));
            if (EndsWith<std::string>(*slot, "_tex")) Set(mtl, slot->substr(0, slot->size() - 4) + "_input_type", nb::int_(2));
        }
        wired.push_back(label + "->" + *slot);
        return true;
    }

    // ao, roughness and metallic out of one packed image.
    std::map<std::string, Texmap*> SplitOrm(const fs::path& file) {
        const std::string name = Text(file.stem().wstring());
        std::map<std::string, Texmap*> out;
        const char* channels[] = {"ao", "roughness", "metallic"};
        if (r_ == Renderer::Corona) {
            // ColorCorrection's channel rewiring, without an OSL loader.
            Texmap* source = Image("orm", file);
            for (int i = 0; i < 3; ++i) {
                Texmap* pick = Map("ColorCorrection", name + "_" + channels[i]);
                Require(pick, "map", Ref(source));
                Require(pick, "rewireMode", nb::int_(3));
                for (const char* p : {"rewireR", "rewireG", "rewireB"}) Require(pick, p, nb::int_(i));
                out[channels[i]] = pick;
            }
            return out;
        }
        if (r_ == Renderer::MaterialX) {
            Texmap* source = Image("orm", file);
            for (int i = 0; i < 3; ++i) {
                Texmap* pick = Osl("extract_color3.osl", name + "_" + channels[i]);
                Require(pick, "In_map", Ref(source));
                Require(pick, "index", nb::int_(i));
                out[channels[i]] = pick;
            }
            return out;
        }
        if (IsOctane(r_)) {
            Texmap* source = Image("orm", file);
            for (int i = 0; i < 3; ++i) {
                Texmap* pick = Map("Channel_picker", name + "_" + channels[i]);
                Require(pick, "texture_tex", Ref(source));
                Set(pick, "texture_input_type", nb::int_(2));
                Require(pick, "colorChannel", nb::int_(i));
                out[channels[i]] = pick;
            }
            return out;
        }
        // UberBitmap2 with its R, G and B outputs (2, 3, 4); it reads an 8-bit file as sRGB unless told Raw.
        Texmap* uber = Map("OSLMap", name);
        const MSTR maxRoot(GetCOREInterface()->GetDir(APP_MAX_SYS_ROOT_DIR));
        const fs::path osl = fs::path(maxRoot.data()) / L"OSL" / L"UberBitmap2.osl";
        Require(uber, "OSLPath", nb::str(PathText(osl).c_str()));
        Set(uber, "OSLAutoUpdate", nb::bool_(true));
        Require(uber, "filename", nb::str(PathText(file).c_str()));
        Set(uber, "filename_colorspace", nb::str("Raw"));
        for (int i = 0; i < 3; ++i) {
            Texmap* pick = Map("MultiOutputChannelTexmapToTexmap", name + "_" + channels[i]);
            Require(pick, "sourceMap", Ref(uber));
            Require(pick, "outputChannelIndex", nb::int_(2 + i));
            out[channels[i]] = pick;
        }
        return out;
    }

    Texmap* Invert(Texmap* gloss) {
        if (r_ == Renderer::MaterialX) {
            Texmap* inv = Osl("invert_float.osl", "GlossToRough");
            Require(inv, "In_map", Ref(gloss));
            Set(inv, "amount", nb::float_(1.0));
            return inv;
        }
        if (IsOctane(r_)) {
            Texmap* inv = Map("Invert_MTX", "GlossToRough");
            Require(inv, "input_tex", Ref(gloss));
            Set(inv, "input_input_type", nb::int_(2));
            return inv;
        }
        Texmap* inv = Map("Output", "GlossToRough");
        Require(inv, "map1", Ref(gloss));
        const std::optional<nb::object> output = MxsGet(inv, "output", t_);
        ReferenceTarget* out = output ? PythonToRef(*output, 0, "output") : nullptr;
        if (!out || !Set(out, "invert", nb::bool_(true))) throw MaxError("could not invert the glossiness map");
        return inv;
    }

    Texmap* NormalNode(Texmap* normal, Texmap* bump) {
        Texmap* node = nullptr;
        switch (r_) {
        case Renderer::Arnold:
            node = Map("ai_normal_map", "NormalMap");
            Require(node, "input_shader", Ref(normal));
            if (bump) {
                Texmap* both = Map("ai_bump2d", "NormalBump");
                Require(both, "bump_map_shader", Ref(bump));
                Require(both, "normal_shader", Ref(node));
                node = both;
            }
            return node;
        case Renderer::Redshift:
            node = Map("RS_Bump_Map", "NormalMap");
            Require(node, "input_map", Ref(normal));
            Require(node, "inputType", nb::int_(1));
            return node;
        case Renderer::VRay:
            node = Map("VRayNormalMap", "NormalMap");
            Require(node, "normal_map", Ref(normal));
            if (bump) Require(node, "bump_map", Ref(bump));
            return node;
        case Renderer::Corona:
            node = Map("CoronaNormal", "NormalMap");
            Require(node, "normalMap", Ref(normal));
            Set(node, "addGamma", nb::bool_(false));
            if (bump) Require(node, "additionalBump", Ref(bump));
            return node;
        case Renderer::MaterialX:  // a tangent-space image to a world-space normal
            node = Osl("normalmap_float.osl", "NormalMap");
            Require(node, "In_map", Ref(normal));
            return node;
        default:
            node = Map("Normal_Bump", "NormalBump");
            Require(node, "normal_map", Ref(normal));
            if (bump) Require(node, "bump_map", Ref(bump));
            return node;
        }
    }

    Texmap* BumpNode(Texmap* bump) {
        switch (r_) {
        case Renderer::Arnold: {
            Texmap* node = Map("ai_bump2d", "Bump");
            Require(node, "bump_map_shader", Ref(bump));
            return node;
        }
        case Renderer::Redshift: {
            Texmap* node = Map("RS_Bump_Map", "Bump");
            Require(node, "input_map", Ref(bump));
            Require(node, "inputType", nb::int_(0));
            return node;
        }
        case Renderer::OpenPbr: case Renderer::Physical: {
            Texmap* node = Map("Normal_Bump", "Bump");
            Require(node, "bump_map", Ref(bump));
            return node;
        }
        default: return bump;
        }
    }

    void Maps(const TextureGroup& maps) {
        std::map<std::string, Texmap*> made;
        bool roughFromOrm = false, metalFromOrm = false;
        auto file = [&](const char* channel) { return maps.Find(channel); };
        if (const fs::path* orm = file("orm")) {
            if (IsFStorm(r_)) {
                skipped.push_back("orm(FStorm takes separate AO, roughness and metallic images)");
            } else if (!file("roughness") || !file("metallic")) {
                std::map<std::string, Texmap*> split = SplitOrm(*orm);
                if (!file("roughness") && split.count("roughness")) {
                    made["roughness"] = split["roughness"];
                    roughFromOrm = true;
                }
                if (!file("metallic") && split.count("metallic")) {
                    made["metallic"] = split["metallic"];
                    metalFromOrm = true;
                }
            }
        }
        // A specular map beside roughness or metalness is an F0 map (Megascans' averages about
        // 0.1); in a specular colour slot it dims every reflection tenfold.
        // Roughness wins over glossiness, so any roughness, metalness or ORM map makes this a metal/roughness material.
        const bool metalRough = file("roughness") || file("metallic") || file("orm");
        for (const auto& [channel, path] : maps.channels) {
            if (channel == "orm" || channel == "ao" || channel == "ior" || made.count(channel)) continue;
            if (channel == "displacement" && !displacement_) continue;
            if (channel == "metallic" && r_ == Renderer::FStorm) continue;
            if (channel == "specular" && metalRough) {
                skipped.push_back("specular(an F0 map of a metal/roughness set)");
                continue;
            }
            if (SlotNames(r_, channel == "glossiness" ? "roughness" : channel).empty()) {
                skipped.push_back(channel + "(no slot on " + cls + ")");
                continue;
            }
            if ((r_ == Renderer::Redshift || IsFStorm(r_)) && channel == "bump" && file("normal")) {
                skipped.push_back("bump(one bump input; the normal map has it)");
                continue;
            }
            if (r_ == Renderer::MaterialX && channel == "bump" && file("normal")) {
                skipped.push_back("bump(a bump_map hides geometry_normal_map, which the normal map has)");
                continue;
            }
            if (channel == "glossiness" && (file("roughness") || (file("orm") && !IsFStorm(r_)))) {
                skipped.push_back("glossiness(roughness takes the slot)");
                continue;
            }
            made[channel] = Image(channel, path, IsFStorm(r_) && channel == "normal");
        }

        if (file("ao") || file("orm")) skipped.push_back("ao(not multiplied into the base colour: the renderer occludes)");
        if (made.count("diffuse")) Wire("diffuse", made["diffuse"], "diffuse");

        if (made.count("roughness")) {
            Wire("roughness", made["roughness"], roughFromOrm ? "roughness(orm)" : "roughness");
        } else if (made.count("glossiness")) {
            Texmap* gloss = made["glossiness"];
            if (r_ == Renderer::FStormPbr) {
                Require(gloss, "color_correct_on", nb::bool_(true));
                Require(gloss, "inverted", nb::bool_(true));
                Wire("roughness", gloss, "glossiness(inverted)");
            } else if (r_ == Renderer::FStorm) {
                Set(mtl, "refl_glossiness_invert", nb::int_(0));
                Wire("roughness", gloss, "glossiness");
            } else {
                Wire("roughness", Invert(gloss), "glossiness(inverted)");
            }
        }
        if (r_ == Renderer::FStorm && made.count("roughness")) Set(mtl, "refl_glossiness_invert", nb::int_(1));

        if (made.count("metallic")) Wire("metallic", made["metallic"], metalFromOrm ? "metallic(orm)" : "metallic");
        else if (r_ == Renderer::FStorm && file("metallic")) skipped.push_back("metallic(the FStorm material has none; use FStormPBR)");

        Texmap* bump = made.count("bump") ? made["bump"] : nullptr;
        if (made.count("normal")) {
            if (IsFStorm(r_)) {
                Wire("normal", made["normal"], "normal");
            } else if (IsOctane(r_)) {
                Wire("normal", made["normal"], "normal");
                if (bump) Wire("bump", bump, "bump");
            } else {
                Wire("normal", NormalNode(made["normal"], bump), bump ? "normal+bump" : "normal");
                // PhysicalMaterial's bump_map_amt defaults to 0.3, a normal map at 30%.
                if (r_ == Renderer::OpenPbr || r_ == Renderer::Physical) Set(mtl, "bump_map_amt", nb::float_(1.0));
            }
        } else if (bump) {
            Wire("bump", BumpNode(bump), "bump");
        }

        for (const char* channel : {"displacement", "opacity", "emission", "translucency", "specular"}) {
            const std::string c = channel;
            if (!made.count(c)) {
                if (c == "displacement" && file("displacement") && !displacement_) skipped.push_back("displacement(off)");
                continue;
            }
            Texmap* tex = made[c];
            if (c == "emission") {
                if (r_ == Renderer::Corona) Set(mtl, "selfIllumLevel", nb::float_(1.0));
                // OpenPBR's and Redshift's emission_weight and Arnold's emission default to 0, which hides the map.
                if (r_ == Renderer::OpenPbr || r_ == Renderer::MaterialX || r_ == Renderer::Redshift)
                    Set(mtl, "emission_weight", nb::float_(1.0));
                if (r_ == Renderer::Arnold) Set(mtl, "emission", nb::float_(1.0));
                if (IsFStorm(r_)) {
                    Set(mtl, "emission_enabled", nb::bool_(true));
                    Set(mtl, "emission_power", nb::float_(1.0));
                }
            }
            if (c == "translucency" && r_ == Renderer::Corona) {
                Set(mtl, "useThinMode", nb::bool_(true));
                Set(mtl, "translucencyFraction", nb::float_(0.5));
            }
            if (c == "displacement" && IsFStorm(r_)) Set(mtl, "displacement_on", nb::bool_(true));
            if (c == "displacement" && r_ == Renderer::Redshift) {
                // displacement_input takes an RS_Displacement, which reads the image as a height field.
                Texmap* node = Map("RS_Displacement", "Displacement");
                Require(node, "texMap_map", Ref(tex));
                tex = node;
            }
            if (c == "displacement" && IsOctane(r_)) {
                // Octane's displacement slot takes a Texture_displacement, not an image.
                Texmap* node = Map("Texture_displacement", "Displacement");
                Require(node, "texture_tex", Ref(tex));
                Set(node, "texture_input_type", nb::int_(2));
                tex = node;
            }
            Wire(c, tex, c);
        }
        if (file("ior")) skipped.push_back("ior(no map slot)");
    }

    void Constant(const std::string& what, nb::handle value, const std::string& shown) {
        const std::vector<std::string> names = ConstantNames(r_, what);
        const std::optional<std::string> set = names.empty() ? std::nullopt : SetFirst(mtl, names, value);
        if (set) constants.push_back(what + "=" + shown + "->" + *set);
        else skipped.push_back(what + "(no property on " + cls + ")");
    }

    void Constants(const Decision& d) {
        if (d.bind == Bind::FileSet || !d.slot) return;
        const AuthoredSlot& slot = *d.slot;
        const TextureGroup& maps = d.maps;
        const bool orm = maps.Find("orm") && !IsFStorm(r_);  // FStorm takes no ORM image
        const bool hasRough = maps.Find("roughness") || maps.Find("glossiness") || orm;
        const bool hasMetal = (maps.Find("metallic") && r_ != Renderer::FStorm) || orm;
        std::optional<float> roughness = slot.roughness, metalness = slot.metalness;
        if (d.glass) {
            metalness = 0.0f;
            if (!hasRough) roughness = 0.0f;
        }
        auto number = [](float v) {
            char text[32];
            std::snprintf(text, sizeof text, "%.3g", v);
            return std::string(text);
        };
        if (slot.base && !maps.Find("diffuse") && !d.glass)
            Constant("base_color", nb::make_tuple(slot.base->r, slot.base->g, slot.base->b),
                     "(" + number(slot.base->r) + ", " + number(slot.base->g) + ", " + number(slot.base->b) + ")");
        if (roughness && !hasRough) {
            const float v = std::clamp(*roughness, 0.0f, 1.0f);
            if (r_ == Renderer::FStorm) {
                if (Set(mtl, "refl_glossiness", nb::float_(1.0f - v))) constants.push_back("roughness=" + number(v) + "->refl_glossiness=1-r");
            } else {
                Constant("roughness", nb::float_(v), number(v));
            }
        }
        if (metalness && !hasMetal) {
            const float v = std::clamp(*metalness, 0.0f, 1.0f);
            if (r_ == Renderer::Corona) {
                if (Set(mtl, "metalnessMode", nb::int_(v >= 0.5f ? 1 : 0))) constants.push_back("metalness=" + number(v) + "->metalnessMode");
            } else if (r_ != Renderer::FStorm) {
                Constant("metalness", nb::float_(v), number(v));
            }
        }
        if (d.glass) {
            if (r_ == Renderer::VRay || IsFStorm(r_)) {
                if (Set(mtl, "refraction", nb::make_tuple(1.0, 1.0, 1.0))) constants.push_back("glass->refraction=white");
                else skipped.push_back("glass(no refraction on " + cls + ")");
            } else {
                Constant("glass", nb::float_(1.0), "1");
            }
        }
    }
};

// Puts a material where a decision says, and only there.
static size_t Place(Mtl* mtl, const std::vector<SlotUse>& uses) {
    size_t placed = 0;
    for (const SlotUse& use : uses) {
        if (!InScene(use.node)) continue;
        if (use.sub < 0) {
            use.node->SetMtl(mtl);
            ++placed;
            continue;
        }
        Mtl* multi = use.node->GetMtl();
        if (!multi || !multi->IsMultiMtl() || use.sub >= multi->NumSubMtls()) continue;
        multi->SetSubMtl(use.sub, mtl);
        ++placed;
    }
    return placed;
}

static nb::list UsesList(const std::vector<SlotUse>& uses) {
    nb::list out;
    for (const SlotUse& use : uses) {
        if (!InScene(use.node)) continue;
        out.append(nb::make_tuple(Wrap(use.node), use.sub < 0 ? nb::object(nb::none()) : nb::object(nb::int_(use.sub))));
    }
    return out;
}

static nb::list StrList(const std::vector<std::string>& items) {
    nb::list out;
    for (const std::string& item : items) out.append(nb::str(item.c_str()));
    return out;
}

// ── smart_import() ───────────────────────────────────────────────

static nb::dict SmartImport(const fs::path& path, const std::optional<fs::path>& textureFolder, bool recursive,
                            const std::optional<double>& gridSpacing, const std::string& lodFilter,
                            const std::string& namePattern, const std::string& excludePattern,
                            const std::string& materialClass,
                            const std::optional<std::map<std::string, std::string>>& bindingsArg, bool displacement,
                            bool dryRun) {
    RequireMain();
    const std::string lod = Lower(lodFilter);
    if (lod != "lod0" && lod != "all")
        throw BadParam("lod_filter must be 'lod0' (only *_LOD0 and untagged meshes) or 'all', not '" + lodFilter + "'");
    if (gridSpacing && !(*gridSpacing > 0.0))
        throw BadParam("grid_spacing must be a positive distance, or None to keep the files' own positions");
    const Renderer renderer = RendererOf(materialClass);
    const std::map<std::string, std::string> bindings = bindingsArg ? *bindingsArg : std::map<std::string, std::string>{};

    const fs::path given = Absolute(path);
    std::error_code ec;
    size_t lodSkipped = 0, filteredOut = 0;
    std::vector<fs::path> meshes;
    fs::path root;
    const bool lone = fs::is_regular_file(given, ec);
    if (lone) {
        if (!HasExtension(given, kMeshExtensions))
            throw BadParam("'" + PathText(given) + "' is not a file smart_import imports (.max, .fbx, .obj, .glb, .gltf, "
                           ".usd*, .abc, ...)");
        meshes.push_back(given);
        root = AssetRoot(given);
    } else {
        root = RequireFolder(given, "file or folder");
        meshes = MeshFiles(root, recursive, lod == "lod0", namePattern, excludePattern, lodSkipped, filteredOut);
    }
    const bool hasOther = std::any_of(meshes.begin(), meshes.end(), [](const fs::path& m) { return KindOf(m) == AssetKind::Other; });
    const bool hasUsd = std::any_of(meshes.begin(), meshes.end(), [](const fs::path& m) { return KindOf(m) == AssetKind::Usd; });

    // The class every rebuilt slot gets, checked before anything is imported (only when needed).
    std::string targetClass;
    if (renderer != Renderer::Keep && (hasOther || (renderer == Renderer::MaterialX && hasUsd))) {
        for (const char* candidate : SpecOf(renderer).classes)
            if (FindClass(candidate, {MATERIAL_CLASS_ID})) {
                targetClass = candidate;
                break;
            }
        if (targetClass.empty())
            throw NotFound(std::string(SpecOf(renderer).label) + " is not installed in this 3ds Max (no " +
                           SpecOf(renderer).classes.front() + " material class)");
    }
    const std::optional<fs::path> materialXOsl = renderer == Renderer::MaterialX ? MaterialXOslRoot() : std::nullopt;
    if (renderer == Renderer::MaterialX && (hasOther || hasUsd) && !materialXOsl)
        throw NotFound("material_class 'MaterialX' needs the MaterialX OSL nodes of USD for 3ds Max " +
                       std::to_string(MAX_SDK_VERSION) + " (MaterialX_plugin/Contents/OSL/MaterialX), which is not installed");

    const bool separateTextures = textureFolder.has_value();
    const fs::path textureRoot = textureFolder ? RequireFolder(*textureFolder, "texture folder") : root;
    // A lone file's own asset folder is searched through (its maps sit in textures/ and the like).
    std::vector<fs::path> textures = Scan(textureRoot, recursive || (lone && !separateTextures), kImageExtensions);
    // Arnold's auto-generated caches ("name_sRGB_<space>.png.tx") are copies of the images beside them.
    EraseIf(textures, [](const fs::path& t) {
        return Extension(t) == L".tx" && HasExtension(fs::path(t).replace_extension(), kImageExtensions);
    });

    // The file's own match, for files whose slots neither reference nor name a set.
    std::vector<fs::path> eligible;
    std::vector<size_t> eligibleIndex;
    for (size_t i = 0; i < meshes.size(); ++i) {
        if (KindOf(meshes[i]) != AssetKind::Other) continue;  // these keep the materials they carry
        eligible.push_back(meshes[i]);
        eligibleIndex.push_back(i);
    }
    const std::vector<std::optional<TextureGroup>> matched = MatchTextures(eligible, textures);

    std::vector<AssetPlan> plans(meshes.size());
    for (size_t i = 0; i < meshes.size(); ++i) {
        AssetPlan& plan = plans[i];
        plan.file = meshes[i];
        plan.kind = KindOf(meshes[i]);
        plan.scope = textures;
        if (!separateTextures) {
            const fs::path assetRoot = AssetRoot(meshes[i]);
            if (lone) {
                plan.localScope = true;
            } else if (_wcsicmp(assetRoot.c_str(), root.c_str()) != 0) {
                std::vector<fs::path> local;
                for (const fs::path& t : textures)
                    if (IsUnder(t, assetRoot)) local.push_back(t);
                if (!local.empty()) {
                    plan.scope = std::move(local);
                    plan.localScope = true;
                }
            }
        }
        if (plan.kind == AssetKind::Other) plan.sets = SetsOf(plan.scope);
    }
    for (size_t k = 0; k < eligible.size(); ++k)
        if (matched[k]) {
            // Named by the set most of its maps come from, so it reads like the sets listed beside it.
            TextureGroup group = *matched[k];
            std::map<std::wstring, int> votes;
            for (const auto& [channel, file] : group.channels)
                if (const std::optional<TextureChannel> found = DetectChannel(file)) ++votes[found->key];
            group.name = MeshKey(eligible[k]);
            int most = 0;
            for (const auto& [key, n] : votes)
                if (n > most) {
                    group.name = key;
                    most = n;
                }
            plans[eligibleIndex[k]].fileSet = std::move(group);
        }

    const std::optional<Class_ID> gltfImporter = [] () -> std::optional<Class_ID> {
        if (ClassDesc* cd = FindClass(kGltfImporter, {SCENE_IMPORT_CLASS_ID})) return cd->ClassID();
        return std::nullopt;
    }();
    // USD imports under the reader that makes MaterialX surfaces OpenPBR_Material, unless 'keep'.
    const bool usdReader = renderer != Renderer::Keep;
    auto importerOf = [&](AssetKind kind) -> std::string {
        if (kind == AssetKind::Scene) return "merge";
        if (kind == AssetKind::Gltf) return gltfImporter ? kGltfImporter : "default (KHRglTFImporter is not installed)";
        if (kind == AssetKind::Usd && usdReader)
            return materialXOsl ? "USDImporter, MaterialX surfaces as OpenPBR_Material with MaterialX nodes"
                                : "USDImporter, MaterialX surfaces as OpenPBR_Material";
        return "default";
    };

    nb::dict report;
    nb::list skipped, failed;
    std::vector<std::string> warnings;
    if (dryRun) {
        nb::list plan;
        for (const AssetPlan& p : plans) {
            if (const size_t count = NodesFrom(p.file)) {
                skipped.append(AssetEntry(p.file, "already imported: " + std::to_string(count) + " node(s) in the scene came from it"));
                continue;
            }
            nb::dict entry = AssetEntry(p.file, "");
            entry["importer"] = importerOf(p.kind);
            nb::dict sets;
            for (const auto& [key, group] : p.sets) sets[KeyText(key).c_str()] = MapsDict(group);
            entry["texture_sets"] = sets;
            entry["file_set"] = p.fileSet ? nb::object(nb::str(KeyText(p.fileSet->name).c_str())) : nb::none();
            plan.append(entry);
        }
        report["plan"] = plan;
        report["skipped"] = skipped;
        report["lod_skipped"] = lodSkipped;
        report["filtered_out"] = filteredOut;
        return report;
    }

    const size_t columns = std::max<size_t>(1, size_t(std::ceil(std::sqrt(double(meshes.size())))));
    nb::list imported;
    // Texture sets in reach of an imported file, and the image files any slot took, over all files.
    struct ReachableSet {
        std::wstring key;
        std::wstring folder;
        const TextureGroup* group = nullptr;
    };
    std::vector<ReachableSet> reachable;
    std::set<std::pair<std::wstring, std::wstring>> reachableSeen;
    std::set<std::wstring> used;
    for (size_t i = 0; i < meshes.size(); ++i) {
        const AssetPlan& plan = plans[i];
        const fs::path& mesh = plan.file;
        if (const size_t count = NodesFrom(mesh)) {
            skipped.append(AssetEntry(mesh, "already imported: " + std::to_string(count) +
                                                " node(s) in the scene came from it (user property mx_import_source); "
                                                "delete them to import it again"));
            continue;
        }
        std::vector<Node> nodes;
        std::optional<fs::path> mtlx;
        std::string importer = importerOf(plan.kind);
        std::vector<std::string> fileWarnings;
        try {
            if (plan.kind == AssetKind::Scene) {
                nodes = MergeNodes(mesh, {}, MERGE_DUPS_RENAME, MERGE_DUP_MTL_USE_SCENE);
            } else if (plan.kind == AssetKind::Gltf && gltfImporter) {
                Class_ID id = *gltfImporter;
                nodes = ImportNodes(mesh, &id);
            } else if (plan.kind == AssetKind::Usd && usdReader) {
                nodes = ImportUsdNodes(mesh, materialXOsl, fileWarnings);
            } else {
                nodes = ImportNodes(mesh);
            }
        } catch (const std::exception& e) {
            failed.append(AssetEntry(mesh, e.what()));
            for (const std::string& w : fileWarnings) warnings.push_back(Text(mesh.filename().wstring()) + ": " + w);
            continue;
        }
        if (nodes.empty()) {
            failed.append(AssetEntry(mesh, "the importer created no objects"));
            continue;
        }
        // USD brings its MaterialX materials from a sibling .mtlx.
        if (plan.kind == AssetKind::Usd) {
            fs::path candidate = fs::path(mesh).replace_extension(L".mtlx");
            if (fs::is_regular_file(candidate, ec)) {
                try {
                    const std::vector<Node> more = ImportNodes(candidate);
                    nodes.insert(nodes.end(), more.begin(), more.end());
                    mtlx = candidate;
                } catch (const std::exception& e) {
                    fileWarnings.push_back("its .mtlx did not import: " + std::string(e.what()));
                }
            }
        }
        TagSource(nodes, mesh);
        if (gridSpacing)
            PlaceOnGrid(nodes, double(i % columns) * *gridSpacing, double(i / columns) * *gridSpacing);

        std::vector<AuthoredSlot> slots;
        std::vector<INode*> bare;
        CollectSlots(nodes, slots, bare);
        // USD and glTF carry their materials, so a mesh without one is the file's or the importer's gap.
        if (!bare.empty() && (plan.kind == AssetKind::Usd || plan.kind == AssetKind::Gltf)) {
            std::vector<std::string> names;
            for (size_t k = 0; k < bare.size() && k < 5; ++k) names.push_back("'" + Text(bare[k]->GetName()) + "'");
            if (bare.size() > names.size()) names.push_back("and " + std::to_string(bare.size() - names.size()) + " more");
            fileWarnings.push_back(std::to_string(bare.size()) + " mesh(es) came without a material: " + Join(names) +
                                   " (the file binds none to them, or the importer could not convert theirs)");
        }
        if (plan.kind == AssetKind::Gltf && !gltfImporter)
            fileWarnings.push_back("imported with the default glTF importer: its materials may be glTFMaterial");
        if (plan.kind != AssetKind::Other) {
            if (!bindings.empty())
                fileWarnings.push_back("bindings was ignored (this format keeps the materials it carries)");
            if (renderer != Renderer::Keep && renderer != Renderer::OpenPbr &&
                !(plan.kind == AssetKind::Usd && renderer == Renderer::MaterialX))
                fileWarnings.push_back("material_class='" + materialClass +
                                       "' does not convert this format's materials; it keeps its own");
        }
        const std::vector<Decision> decisions =
            Decide(plan, slots, bare, targetClass, renderer == Renderer::Keep, bindings, fileWarnings);

        nb::list materials;
        for (const Decision& d : decisions) {
            for (const auto& [channel, file] : d.maps.channels) used.insert(SourceKey(file.wstring()));
            for (const fs::path& file : d.referenced) used.insert(SourceKey(file.wstring()));
            nb::dict entry;
            entry["authored"] = d.slot ? nb::object(nb::str(d.slot->name.c_str())) : nb::none();
            entry["authored_class"] = d.slot ? nb::object(nb::str(d.slot->cls.c_str())) : nb::none();
            entry["bind"] = BindName(d.bind);
            entry["texture_set"] = d.set ? nb::object(nb::str(KeyText(*d.set).c_str())) : nb::none();
            entry["maps"] = MapsDict(d.maps);
            entry["slots"] = UsesList(d.uses);
            entry["reason"] = d.reason;
            // Every entry has every key; what was not built is the importer's material.
            entry["material"] = d.slot ? RefToPython(d.slot->mtl) : nb::none();
            entry["class"] = d.slot ? nb::object(nb::str(d.slot->cls.c_str())) : nb::none();
            entry["wired"] = nb::list();
            entry["skipped"] = nb::list();
            entry["constants"] = nb::list();
            entry["error"] = nb::none();
            if (d.bind == Bind::Authored) {
                materials.append(entry);
                continue;
            }
            const std::string name = d.slot ? d.slot->name : d.set ? KeyText(*d.set) : Text(mesh.stem().wstring());
            MaterialBuild build(renderer, displacement);
            try {
                build.Build(d, name);
            } catch (const std::exception& e) {
                entry["error"] = std::string("the material was not built, the importer's is kept: ") + e.what();
                fileWarnings.push_back(name + ": " + e.what());
                materials.append(entry);
                continue;
            }
            if (!Place(build.mtl, d.uses)) {
                build.mtl->DeleteMe();
                entry["error"] = std::string("the material was built but its slots are gone; nothing was changed");
                fileWarnings.push_back(name + ": its slots are gone");
                materials.append(entry);
                continue;
            }
            // The viewport builds a new material's shader on its first change message.
            build.mtl->NotifyDependents(FOREVER, PART_ALL, REFMSG_CHANGE);
            entry["material"] = RefToPython(build.mtl);
            entry["class"] = build.cls;
            entry["wired"] = StrList(build.wired);
            entry["skipped"] = StrList(build.skipped);
            entry["constants"] = StrList(build.constants);
            materials.append(entry);
        }

        const std::wstring assetKey = AssetKey(mesh);
        const std::wstring folderLabel = AssetRoot(mesh).filename().wstring();
        for (const auto& [key, group] : plan.sets) {
            if (!(plan.localScope || StrictMatch(assetKey, key) || FuzzyMatch(assetKey, key))) continue;
            if (group.channels.empty()) continue;
            const std::wstring firstFile = SourceKey(group.channels.front().second.wstring());
            if (reachableSeen.emplace(key, firstFile).second) reachable.push_back({key, folderLabel, &group});
        }

        nb::dict entry = AssetEntry(mesh, "");
        entry["importer"] = importer;
        entry["nodes"] = nodes;
        entry["materials"] = materials;
        entry["mtlx"] = mtlx ? nb::object(nb::str(PathText(*mtlx).c_str())) : nb::none();
        entry["warnings"] = StrList(fileWarnings);
        for (const std::string& w : fileWarnings) warnings.push_back(Text(mesh.filename().wstring()) + ": " + w);
        imported.append(entry);
    }
    // Sets in reach that no slot of any file took: a slot may have missed its maps.
    nb::dict unused;
    std::map<std::wstring, int> unusedCounts;
    std::vector<const ReachableSet*> unusedSets;
    for (const ReachableSet& item : reachable) {
        const bool taken = std::any_of(item.group->channels.begin(), item.group->channels.end(), [&](const auto& c) {
            return used.count(SourceKey(c.second.wstring())) > 0;
        });
        if (!taken) {
            unusedSets.push_back(&item);
            ++unusedCounts[item.key];
        }
    }
    for (const ReachableSet* item : unusedSets) {
        std::string label = KeyText(item->key);
        if (unusedCounts[item->key] > 1 && !item->folder.empty()) label = Text(item->folder) + "/" + label;
        unused[label.c_str()] = MapsDict(*item->group);
    }
    if (nb::len(unused)) {
        std::vector<std::string> keys;
        for (auto [key, value] : unused) keys.push_back(nb::cast<std::string>(key));
        warnings.push_back("texture sets no slot took: " + Join(keys) +
                           " (a slot may be missing its maps; bindings={'<material name>': '<set>'} routes one)");
    }
    report["imported"] = imported;
    report["skipped"] = skipped;
    report["failed"] = failed;
    report["unused_texture_sets"] = unused;
    report["warnings"] = StrList(warnings);
    report["lod_skipped"] = lodSkipped;
    report["filtered_out"] = filteredOut;
    return report;
}

// ── Binding ──────────────────────────────────────────────────────

void BindFiles(nb::module_& m) {
    m.def("scene_file", &SceneFile, "Path of the open .max file, or None while the scene is untitled.");
    m.def("scene_info", &SceneInfo,
          "The open scene: its file (None while untitled), whether it has unsaved changes, its object count and the "
          "faces of the evaluated meshes, triangulated. Keys: {'file', 'unsaved', 'objects', 'faces'}.");
    m.def("hold", &HoldScene, "Save the scene to the hold buffer (Edit > Hold) for fetch().");
    m.def("fetch", &FetchScene,
          "Restore what hold() held (Edit > Fetch), dropping the changes since; refuses a hold made elsewhere or "
          "for another scene.");
    m.def("reset", &ResetScene,
          "Reset to an empty scene (File > Reset); refuses while the scene has work that was never saved.");
    m.def("save", &SaveScene,
          "Save the scene to its own file and return the path; an untitled scene raises (never Save As).");
    m.def("file_info", &FileInfoOf, "path"_a, "objects"_a = false, "classes"_a = false,
          "A .max file's metadata without opening it: its path and size in bytes, the created and modified times "
          "(UTC), title, subject, author, comments and properties it holds, plus 'objects' (names) and 'classes' "
          "(plugin classes by kind) when asked. A list of paths gives a list of reports, where an unreadable file "
          "reports only its 'path' and 'error'. Keys: {'path', 'size'?, 'created'?, 'modified'?, 'title'?, "
          "'subject'?, 'author'?, 'comments'?, 'properties'?, 'objects'?, 'classes'?, 'error'?}.");
    m.def("search_max_files", &SearchMaxFiles, "folder"_a, "pattern"_a = "*", "recursive"_a = true,
          "The .max files under folder with objects named like pattern: [{'path', 'objects', 'names'}], objects "
          "being the file's object count and names the ones that match: "
          "search_max_files('D:/lib', 'chair*'); then merge(hit['path'], hit['names']).");
    m.def("merge", &MergeFile, "path"_a, "names"_a = nb::none(), "duplicates"_a = "rename", "materials"_a = "rename",
          "Merge a .max file's objects (all, or names) and return the new nodes. Name clashes: duplicates='rename', "
          "'skip', 'merge' (keep both) or 'delete_old'; materials='rename', 'scene' or 'merged'.");
    m.def("import_file", &ImportFile, "path"_a,
          "Import a file (FBX, OBJ, USD, ...) with its importer's defaults, no dialogs, and return the new nodes.");
    m.def("smart_import", &SmartImport, "path"_a, "texture_folder"_a = nb::none(), "recursive"_a = true,
          "grid_spacing"_a = nb::none(), "lod_filter"_a = "lod0", "name_pattern"_a = "", "exclude_pattern"_a = "",
          "material_class"_a = "OpenPBR_Material", "bindings"_a = nb::none(), "displacement"_a = false,
          "dry_run"_a = false,
          "Import an asset file, or the mesh files under a folder, and give every material slot the importer made a "
          "material_class material from the texture set that slot belongs to: the maps it references (plus the "
          "maps of that set the format dropped: metalness, roughness or a packed ORM, normal, bump, opacity, height, "
          "emission), else a set its name matches, else, when no slot of the file references or names a set, the file's own match by "
          "name; with none, its own colour, roughness and metalness (glass by name: transmissive). Slots of a "
          "Multi/Sub-Object are bound one by one and stay in place. .gltf/.glb import with Khronos' KHRglTFImporter "
          "and keep the materials it builds, as .max merges and USD keep theirs; MaterialX surfaces authored "
          "in a USD file (standard_surface, open_pbr_surface), which the USD importer leaves out, become "
          "OpenPBR_Material unless material_class is 'keep', and a USD or glTF mesh that still has no material "
          "is named in warnings. A file whose "
          "nodes are in the scene (user property mx_import_source) is skipped. grid_spacing lays the files out on "
          "an XY grid; None keeps their positions. material_class: OpenPBR_Material, MaterialX (an "
          "OpenPBR_Material whose textures, USD's included, are the MaterialX OSL nodes USD for 3ds Max ships; "
          "normals go to geometry_normal_map), PhysicalMaterial, ai_standard_surface, RS_Standard_Material, "
          "VRayMtl, CoronaPhysicalMtl, FStorm, FStormPBR, Octane, or 'keep' (the importer's own). bindings routes "
          "slots by material name glob (the longest match wins): "
          "{'*_lens': 'glass', 'Body*': 'camera_01_body', 'Decal': 'keep'}, a value being a texture set, 'glass', "
          "'constant' or 'keep'. displacement=True also wires height maps (off by default: an unscaled height map "
          "can tear a mesh apart). dry_run=True lists each file's importer and texture sets without importing: "
          "{'plan', 'skipped', 'lod_skipped', 'filtered_out'}. Each imported entry is {'path', 'name', 'importer', "
          "'nodes', 'materials', 'mtlx', 'warnings'}, each material {'authored', 'authored_class', 'bind' "
          "(referenced, set, file_set, glass, constant or authored), 'texture_set', 'maps', 'slots' [(node, "
          "sub-material index or None)], 'reason', 'material' (the Material now in those slots), 'class', 'wired', "
          "'skipped', 'constants', 'error'?}. Keys: {'imported', 'skipped', 'failed', 'unused_texture_sets', "
          "'warnings', 'lod_skipped', 'filtered_out'}.");
}

} // namespace MX_ABI_TAG
} // namespace mx
