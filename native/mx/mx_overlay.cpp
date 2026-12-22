// The scene's visible edges over a photo, seen through a camera (mx.overlay).
//
// On the main thread only what 3ds Max has to answer there: the camera, each object's place and
// a pointer to its mesh, once for all instances of an object. Reading the meshes and drawing
// (mcp_bridge/edge_raster.h) run on every core while the main thread waits, so nothing changes
// under them. No view, render setting or node is touched.
#include "mx_common.h"
#include "mcp_bridge/edge_raster.h"

#include <mnmesh.h>
#include <nanobind/stl/tuple.h>
#include <polyobj.h>
#include <render.h>
#include <triobj.h>

#include <chrono>
#include <map>
#include <memory>
#include <unordered_map>

namespace mx {
inline namespace MX_ABI_TAG {

using Clock = std::chrono::steady_clock;
static double Since(Clock::time_point start) { return std::chrono::duration<double>(Clock::now() - start).count(); }

static_assert(sizeof(::Face) == sizeof(EdgeRaster::Triangle), "a Face is read as a Triangle");

// ---- what 3ds Max is asked for

// What render meshes ask of a view: nothing here depends on it.
struct NoView : View {
    NoView() { worldToView.IdentityMatrix(); screenW = 640; screenH = 480; }
    Point2 ViewToScreen(Point3 p) override { return Point2(p.x, p.y); }
};

// Calls take(block, parameter) for every parameter of an object until it returns true.
template <class Take>
static bool AnyParameter(Animatable* owner, Take&& take) {
    for (int b = 0; owner && b < owner->NumParamBlocks(); ++b) {
        IParamBlock2* block = owner->GetParamBlock(b);
        for (int i = 0; block && i < block->NumParams(); ++i) {
            const ParamDef& def = block->GetParamDef(block->IndextoID(i));
            if (def.int_name && take(block, def)) return true;
        }
    }
    return false;
}

// Whether one sees through a material as through glass. Materials of other renderers often tell
// the viewport nothing, so the parameters that hold it are read too.
static bool IsClear(Mtl* mtl, TimeValue t, int depth = 0) {
    if (!mtl || depth > 4) return false;
    constexpr float kClear = 0.4f;
    if (mtl->GetXParency() > kClear) return true;
    static const wchar_t* const weights[] = {L"transmission", L"transmission_weight", L"transparency", L"refractionAmount",
                                             L"levelRefract", L"refr_weight", L"refraction"};
    bool off = false;
    const bool clear = AnyParameter(mtl, [&](IParamBlock2* block, const ParamDef& def) {
        if (def.type == TYPE_BOOL && !_wcsicmp(def.int_name, L"enableTransmission")) off = !block->GetInt(def.ID, t);
        if (off || std::none_of(std::begin(weights), std::end(weights),
                                [&](const wchar_t* name) { return !_wcsicmp(def.int_name, name); })) return false;
        const int type = base_type(def.type);
        if (is_tab(def.type)) return false;
        if (type == TYPE_FLOAT || type == TYPE_PCNT_FRAC) return block->GetFloat(def.ID, t) > kClear;
        if (type == TYPE_RGBA || type == TYPE_POINT3) return Intens(block->GetColor(def.ID, t)) > kClear;
        if (type == TYPE_FRGBA) { const AColor c = block->GetAColor(def.ID, t); return (c.r + c.g + c.b) / 3 > kClear; }
        return false;
    });
    if (clear) return true;
    // A wrapper (shell, blend, two-sided) shows its base.
    for (int i = 0; i < mtl->NumSubMtls(); ++i)
        if (Mtl* sub = mtl->GetSubMtl(i)) return IsClear(sub, t, depth + 1);
    return false;
}

static const char* const kStandIns[] = {"proxy", "procedural", "standin", "alembic"};

struct Materials {
    TimeValue t;
    std::unordered_map<Mtl*, EdgeRaster::Material> known;

    EdgeRaster::Material Of(Mtl* mtl) {
        if (!mtl) return {};
        auto found = known.find(mtl);
        if (found == known.end()) found = known.emplace(mtl, EdgeRaster::Material{uint32_t(known.size() + 1), IsClear(mtl, t)}).first;
        return found->second;
    }

    // What each material id of a node looks like.
    std::vector<EdgeRaster::Material> ById(Mtl* mtl) {
        const int count = mtl && mtl->IsMultiMtl() ? mtl->NumSubMtls() : 0;
        if (count < 1) return {Of(mtl)};
        std::vector<EdgeRaster::Material> slots;
        for (int i = 0; i < count; ++i) slots.push_back(Of(mtl->GetSubMtl(i)));
        // A Multi/Sub-Object material may leave ids out or list them in any order.
        std::vector<int> ids;
        AnyParameter(mtl, [&](IParamBlock2* block, const ParamDef& def) {
            if (_wcsicmp(def.int_name, L"materialIDList")) return false;
            for (int i = 0; i < block->Count(def.ID); ++i) ids.push_back(block->GetInt(def.ID, t, i));
            return true;
        });
        const int last = ids.empty() ? -1 : *std::max_element(ids.begin(), ids.end());
        if (int(ids.size()) != count || last < 0 || last > 0xffff) return slots;
        std::vector<EdgeRaster::Material> out;
        for (int id = 0; id <= last; ++id) out.push_back(slots[id % count]);
        for (int i = 0; i < count; ++i) if (ids[i] >= 0) out[ids[i]] = slots[i];
        return out;
    }
};

// Whether a mesh is only the box a proxy or a procedural shows in the viewport: a render has
// something else there, which the box must neither outline nor hide things behind.
static bool IsStandIn(Object* object, const ::Mesh& mesh) {
    if (mesh.getNumFaces() > 12) return false;
    MSTR name;
    object->GetClassName(name, false);
    const std::string kind = Lower(WideToUtf8(name.data()));
    return std::any_of(std::begin(kStandIns), std::end(kStandIns), [&](const char* part) { return kind.find(part) != std::string::npos; });
}

struct FreeMesh { void operator()(::Mesh* mesh) const { mesh->DeleteThis(); } };

// The scene as edge_raster.h reads it, and what it reads from.
struct Gathered {
    EdgeRaster::Scene scene;
    std::vector<INode*> nodes;                         // by node number
    std::map<std::tuple<const void*, uint32_t, Mtl*>, uint32_t> kin;  // the first node with this parent, or this mesh, and material
    std::vector<std::unique_ptr<::Mesh, FreeMesh>> made;  // meshes an object made for this call
    struct Poly { uint32_t mesh; const MNMesh* source; std::vector<EdgeRaster::Triangle> triangles; };
    std::vector<Poly> polys;                           // read into triangles off the main thread

    uint32_t Add(const ::Mesh& mesh) {
        EdgeRaster::Mesh m;
        m.points = reinterpret_cast<const char*>(&mesh.verts[0]);
        m.pointStride = sizeof(Point3);
        m.pointCount = size_t(mesh.getNumVerts());
        m.triangles = reinterpret_cast<const EdgeRaster::Triangle*>(&mesh.faces[0]);
        m.triangleCount = size_t(mesh.getNumFaces());
        scene.meshes.push_back(m);
        return uint32_t(scene.meshes.size() - 1);
    }
    uint32_t Add(const MNMesh& mesh) {
        EdgeRaster::Mesh m;
        m.points = reinterpret_cast<const char*>(&mesh.V(0)->p);
        m.pointStride = sizeof(MNVert);
        m.pointCount = size_t(mesh.VNum());
        scene.meshes.push_back(m);
        polys.push_back({uint32_t(scene.meshes.size() - 1), &mesh, {}});
        return uint32_t(scene.meshes.size() - 1);
    }

    static size_t TrianglesOf(const MNFace& face) { return face.GetFlag(MN_DEAD) || face.deg < 3 ? 0 : size_t(face.deg - 2); }

    // Polygons into the triangles 3ds Max splits them into.
    void ReadPolys() {
        constexpr int kChunk = 1 << 15;
        struct Piece { size_t poly; int from, to; size_t at; };
        std::vector<Piece> pieces;
        for (size_t p = 0; p < polys.size(); ++p)
            for (int f = 0, all = polys[p].source->FNum(); f < all; f += kChunk) pieces.push_back({p, f, std::min(all, f + kChunk), 0});
        std::vector<size_t> counts(pieces.size());
        EdgeRaster::Parallel(pieces.size(), [&](size_t i) {
            for (int f = pieces[i].from; f < pieces[i].to; ++f) counts[i] += TrianglesOf(*polys[pieces[i].poly].source->F(f));
        });
        std::vector<size_t> sums(polys.size());
        for (size_t i = 0; i < pieces.size(); ++i) { pieces[i].at = sums[pieces[i].poly]; sums[pieces[i].poly] += counts[i]; }
        for (size_t p = 0; p < polys.size(); ++p) polys[p].triangles.resize(sums[p]);
        EdgeRaster::Parallel(pieces.size(), [&](size_t i) {
            const Piece& piece = pieces[i];
            Poly& poly = polys[piece.poly];
            EdgeRaster::Triangle* out = poly.triangles.data() + piece.at;
            Tab<int> split;
            for (int f = piece.from; f < piece.to; ++f) {
                const MNFace& face = *poly.source->F(f);
                const size_t count = TrianglesOf(face);
                if (!count) continue;
                auto put = [&](int a, int b, int c) {
                    *out++ = {{uint32_t(face.vtx[a]), uint32_t(face.vtx[b]), uint32_t(face.vtx[c])}, uint32_t(face.smGroup),
                              uint32_t(face.material) << 16};
                };
                if (count > 1 && face.diag) face.GetTriangles(split);
                if (count > 1 && face.diag && size_t(split.Count()) == 3 * count) {
                    for (size_t k = 0; k < count; ++k) put(split[3 * k], split[3 * k + 1], split[3 * k + 2]);
                } else {
                    for (size_t k = 0; k < count; ++k) put(0, int(k) + 1, int(k) + 2);
                }
            }
        });
        for (Poly& poly : polys) {
            scene.meshes[poly.mesh].triangles = poly.triangles.data();
            scene.meshes[poly.mesh].triangleCount = poly.triangles.size();
        }
    }
};

// The polygons an object renders with, read where they are; null when they have to be asked for as a mesh.
static const MNMesh* RenderedPolys(Object* object, TimeValue t) {
    if (object->ClassID() == polyObjectClassID) return &static_cast<PolyObject*>(object)->GetMesh();
    if (object->ClassID() != EPOLYOBJ_CLASS_ID) return nullptr;
    bool subdivided = false;
    AnyParameter(object, [&](IParamBlock2* block, const ParamDef& def) {
        if (_wcsicmp(def.int_name, L"surfSubdivide")) return false;
        subdivided = block->GetInt(def.ID, t) != 0;
        return true;
    });
    return subdivided ? nullptr : &static_cast<PolyObject*>(object)->GetMesh();
}

static void SetPlace(EdgeRaster::Part& part, const Matrix3& tm) {
    for (int r = 0; r < 4; ++r) {
        const Point3 row = tm.GetRow(r);
        for (int c = 0; c < 3; ++c) part.world[r][c] = row[c];
    }
}

// ---- the camera

// The view through a camera, as 3ds Max gives it to a renderer: lens shift and tilt correction are
// in its transform.
static EdgeRaster::View Through(INode* camera, TimeValue t, double aspect) {
    const ObjectState os = camera->EvalWorldState(t);
    if (!os.obj || os.obj->SuperClassID() != CAMERA_CLASS_ID) throw BadParam(Quoted(camera) + " is no camera");
    ViewParams vp;
    GetCOREInterface()->GetViewParamsFromNode(camera, vp, t);
    EdgeRaster::View view;
    for (int r = 0; r < 4; ++r) {
        const Point3 row = vp.affineTM.GetRow(r);
        for (int c = 0; c < 3; ++c) view.eye[r][c] = row[c];
    }
    view.ortho = vp.projType != PROJ_PERSPECTIVE;
    view.kx = view.ortho ? 2.0 / (400.0 * vp.zoom) : 1.0 / std::tan(0.5 * vp.fov);
    CameraState state;
    Interval valid = FOREVER;
    static_cast<CameraObject*>(os.obj)->EvalCameraState(t, valid, &state);
    if (state.manualClip) { view.nearest = std::max(1e-4, double(state.hither)); view.farthest = state.yon; }
    else if (view.ortho) view.nearest = -std::numeric_limits<double>::infinity();
    // Arnold's picture of a Physical Camera that is tilted and shifted along the same axis is a
    // little larger or smaller than 3ds Max's own (measured: 63 points, within 0.22 pixels after this).
    Renderer* renderer = GetCOREInterface()->GetCurrentRenderer(false);
    if (renderer && renderer->ClassID() == Class_ID(2980329694u, 2688902778u) && !view.ortho) {
        const Point3 tilted = camera->GetObjTMAfterWSM(t).GetRow(2), axis = Normalize(camera->GetObjectTM(t).GetRow(2));
        const double scale = DotProd(tilted, axis);
        if (scale > 0.5 && scale < 2) view.kx *= scale;
    }
    view.ky = view.kx * aspect;
    return view;
}

// The scene's cameras, and the one the active view looks through.
static std::pair<std::vector<Node>, std::optional<Node>> Cameras() {
    RequireMain();
    std::vector<Node> all;
    for (INode* node : AllNodes()) {
        Object* base = node->GetObjectRef() ? node->GetObjectRef()->FindBaseObject() : nullptr;
        if (base && base->SuperClassID() == CAMERA_CLASS_ID) all.push_back(Wrap(node));
    }
    INode* active = GetCOREInterface()->GetActiveViewExp().GetViewCamera();
    return {all, active ? std::optional<Node>(Wrap(active)) : std::nullopt};
}

// ---- the call

static void WithChildren(INode* node, std::unordered_map<INode*, bool>& into) {
    if (!into.emplace(node, true).second) return;
    for (int i = 0; i < node->NumberOfChildren(); ++i) WithChildren(node->GetChildNode(i), into);
}

static nb::object Overlay(NodeArg cameraArg, nb::bytes photo, int width, int height, double aspect,
                          std::tuple<double, double, double, double> crop, double line, NodesOrNone objects) {
    RequireMain();
    const auto start = Clock::now();
    if (width < 8 || height < 8 || width > 8000 || height > 8000 || photo.size() != size_t(width) * height * 3)
        throw BadParam("the photo is given as width * height RGB bytes, 8 to 8000 pixels a side");
    const TimeValue t = Now();
    INode* camera = Resolve(FindNode(cameraArg));
    EdgeRaster::View view = Through(camera, t, aspect);
    std::tie(view.left, view.top, view.right, view.bottom) = crop;
    view.width = width;
    view.height = height;
    view.line = line;

    std::unordered_map<INode*, bool> wanted;
    const bool all = objects.is_none();
    if (!all) for (INode* node : NodeList(objects, "overlay objects")) WithChildren(node, wanted);

    const BOOL unsaved = GetSaveRequiredFlag(), unbacked = GetAutoBackupSaveRequiredFlag();
    Gathered got;
    Materials materials{t, {}};
    NoView noView;
    struct Shared { uint32_t mesh; Matrix3 offset; };
    std::map<std::pair<ReferenceTarget*, INode*>, std::vector<Shared>> meshes;  // by object, and by node under a space warp
    std::vector<std::pair<INode*, const char*>> skipped;
    const bool renderHidden = GetCOREInterface()->GetRendHidden() != 0;
    for (INode* node : AllNodes()) {
        Object* base = node->GetObjectRef();
        if (!base || node->IsTarget()) continue;
        const SClass_ID kind = base->FindBaseObject() ? base->FindBaseObject()->SuperClassID() : 0;
        if (kind != GEOMOBJECT_CLASS_ID && kind != SHAPE_CLASS_ID) continue;
        const char* why = !renderHidden && node->IsNodeHidden(TRUE)                              ? "hidden"
                          : !node->Renderable() || !node->GetPrimaryVisibility() || node->GetVisibility(t) <= 0 ? "not_renderable"
                                                                                                 : nullptr;
        if (why) { skipped.emplace_back(node, why); continue; }
        const auto key = std::make_pair(static_cast<ReferenceTarget*>(base), node->GetProperty(PROPID_HAS_WSM) ? node : nullptr);
        auto found = meshes.find(key);
        if (found == meshes.end()) {
            found = meshes.emplace(key, std::vector<Shared>()).first;
            const ObjectState os = node->EvalWorldState(t);
            const SClass_ID sclass = os.obj ? os.obj->SuperClassID() : 0;
            if (sclass == GEOMOBJECT_CLASS_ID || sclass == SHAPE_CLASS_ID) {
                Matrix3 none;
                none.IdentityMatrix();
                auto* geometry = static_cast<GeomObject*>(os.obj);
                const int several = geometry->NumberOfRenderMeshes();
                if (sclass == SHAPE_CLASS_ID && !static_cast<ShapeObject*>(geometry)->GetRenderable()) {
                    skipped.emplace_back(node, "not_renderable");
                    found->second.push_back({UINT32_MAX, none});
                } else if (const MNMesh* polys = several > 0 ? nullptr : RenderedPolys(os.obj, t)) {
                    if (polys->FNum() > 0 && polys->VNum() > 0) found->second.push_back({got.Add(*polys), none});
                } else {
                    for (int i = 0; i < std::max(1, several); ++i) {
                        BOOL ours = FALSE;
                        ::Mesh* mesh = several > 0 ? geometry->GetMultipleRenderMesh(t, node, noView, ours, i)
                                                   : geometry->GetRenderMesh(t, node, noView, ours);
                        if (!mesh) continue;
                        if (ours) got.made.emplace_back(mesh);
                        if (mesh->getNumFaces() < 1 || mesh->getNumVerts() < 1 || IsStandIn(os.obj, *mesh)) continue;
                        Matrix3 offset = none;
                        Interval valid = FOREVER;
                        if (several > 0) geometry->GetMultipleRenderMeshTM(t, node, noView, i, offset, valid);
                        found->second.push_back({got.Add(*mesh), offset});
                    }
                }
            }
        } else if (!found->second.empty() && found->second.front().mesh == UINT32_MAX) {
            skipped.emplace_back(node, "not_renderable");
        }
        if (found->second.empty()) { skipped.emplace_back(node, "no_surface"); continue; }
        if (found->second.front().mesh == UINT32_MAX) continue;
        const uint32_t number = uint32_t(got.nodes.size());
        got.nodes.push_back(node);
        got.scene.wanted.push_back(all || wanted.count(node));
        // Siblings of one material are a plant's leaves; without a parent, placings of one mesh are.
        INode* parent = node->GetParentNode();
        const bool alone = !parent || parent->IsRootNode();
        got.scene.kin.push_back(got.kin.emplace(std::make_tuple(alone ? nullptr : parent, alone ? found->second.front().mesh : 0,
                                                                node->GetMtl()), number).first->second);
        const Matrix3 tm = node->GetObjTMAfterWSM(t);
        const std::vector<EdgeRaster::Material> looks = materials.ById(node->GetMtl());
        for (const Shared& shared : found->second) {
            EdgeRaster::Part part;
            part.mesh = shared.mesh;
            part.node = number;
            part.materials = looks;
            SetPlace(part, shared.offset * tm);
            got.scene.parts.push_back(std::move(part));
        }
    }
    const double gather = Since(start);

    // Ours alone until it is returned, so it is drawn on in place.
    nb::object picture = nb::steal<nb::object>(PyBytes_FromStringAndSize(photo.c_str(), Py_ssize_t(photo.size())));
    if (!picture.is_valid()) throw nb::python_error();
    auto* rgb = reinterpret_cast<uint8_t*>(PyBytes_AsString(picture.ptr()));
    EdgeRaster::Report report;
    double read = 0;
    {
        nb::gil_scoped_release release;  // other Python threads run on while it draws
        const auto began = Clock::now();
        got.ReadPolys();
        read = Since(began);
        report = EdgeRaster::Draw(got.scene, view, rgb);
    }
    SetSaveRequiredFlag(unsaved, unbacked);

    nb::list drawn, unseen;
    for (size_t i = 0; i < got.nodes.size(); ++i)
        if (got.scene.wanted[i]) (report.seen[i] ? drawn : unseen).append(NodeName(got.nodes[i]));
    nb::dict left, info, seconds;
    for (const auto& [node, why] : skipped) {
        if (!all && !wanted.count(node)) continue;
        if (!left.contains(why)) left[why] = nb::list();
        nb::cast<nb::list>(left[why]).append(NodeName(node));
    }
    seconds["gather"] = gather;
    seconds["read"] = read;
    seconds["sort"] = report.sort;
    seconds["raster"] = report.raster;
    seconds["draw"] = report.draw;
    info["drawn"] = drawn;
    info["unseen"] = unseen;
    info["left"] = left;
    info["output"] = nb::make_tuple(GetCOREInterface()->GetRendWidth(), GetCOREInterface()->GetRendHeight());
    info["triangles"] = report.triangles;
    info["seconds"] = seconds;
    return nb::make_tuple(picture, info);
}

void BindOverlay(nb::module_& m) {
    m.def("_cameras", &Cameras, "The scene's cameras, and the one the active view looks through or None.");
    m.def("_overlay", &Overlay, "camera"_a, "photo"_a, "width"_a, "height"_a, "aspect"_a, "crop"_a, "line"_a = 1.0,
          "objects"_a = nb::none(),
          "The scene's visible edges through a camera, drawn over a photo: (its RGB bytes, what was drawn and left out). "
          "photo is the part `crop` (left, top, right, bottom, 0-1) of a frame of that aspect, as width x height RGB bytes. "
          "mx.overlay is the way to call it.");
}

}  // inline namespace MX_ABI_TAG
}  // namespace mx
