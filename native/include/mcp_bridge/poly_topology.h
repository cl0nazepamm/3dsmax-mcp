#pragma once
// The work on polygon arrays before they become an Editable Poly: join coincident points, find the faces
// that share an edge, turn them the same way round. No 3ds Max SDK; linear in the number of face corners.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace PolyTopology {

struct Polygons {
    std::vector<double> points;   // x, y, z of each vertex
    std::vector<int> degrees;     // number of corners of each face
    std::vector<int> corners;     // vertex of each corner, face after face, from 0
    std::vector<double> uvs;      // u, v of each corner, or empty
    std::vector<int> materials;   // material ID of each face, or empty

    int VertCount() const { return int(points.size() / 3); }
    int FaceCount() const { return int(degrees.size()); }
};

struct Report {
    int flipped = 0;    // faces turned round to agree with their neighbours
    int inward = 0;     // closed parts whose faces look inside
    int openEdges = 0;  // edges with one face
    int loose = 0;      // vertices no face uses
    int welded = 0;     // vertices joined to another
    int dropped = 0;    // faces the joining left without an area
};

inline std::string FaceLabel(int face) { return "faces[" + std::to_string(face) + "]"; }

inline uint64_t Mix(uint64_t h) {
    h ^= h >> 30; h *= 0xbf58476d1ce4e5b9ull;
    h ^= h >> 27; h *= 0x94d049bb133111ebull;
    return h ^ (h >> 31);
}

// Open addressing over the indices of an array the caller owns: one int a slot.
class IndexTable {
public:
    explicit IndexTable(size_t most) {
        size_t size = 16;
        while (size < most + most / 2) size *= 2;
        slots_.assign(size, -1);
        mask_ = size - 1;
    }
    // The slot holding an index that `same` accepts, or the free slot where it belongs.
    template <typename Same>
    int& At(uint64_t hash, Same&& same) {
        size_t i = size_t(hash) & mask_;
        while (slots_[i] >= 0 && !same(slots_[i])) i = (i + 1) & mask_;
        return slots_[i];
    }

private:
    std::vector<int> slots_;
    size_t mask_ = 0;
};

// Vertex numbers counted from base become numbers from 0; anything a face cannot be made of is refused by name.
inline void Check(Polygons& p, int base) {
    const int verts = p.VertCount(), faces = p.FaceCount();
    if (p.points.size() % 3 || verts < 3) throw std::invalid_argument("a mesh needs at least 3 vertices of x, y, z");
    if (!faces) throw std::invalid_argument("a mesh needs at least one face");
    for (size_t i = 0; i < p.points.size(); ++i)
        if (!(std::fabs(p.points[i]) < 1e18))
            throw std::invalid_argument("vertices[" + std::to_string(i / 3) + "] must be three finite numbers");
    std::vector<int> user(size_t(verts), -1);
    size_t at = 0;
    for (int f = 0; f < faces; ++f) {
        const int degree = p.degrees[size_t(f)];
        if (degree < 3) throw std::invalid_argument(FaceLabel(f) + " needs at least three vertices");
        if (at + size_t(degree) > p.corners.size()) throw std::invalid_argument("corners and degrees do not match");
        for (int k = 0; k < degree; ++k, ++at) {
            const int v = p.corners[at] -= base;
            if (v < 0 || v >= verts)
                throw std::invalid_argument(FaceLabel(f) + " uses vertex " + std::to_string((long long)v + base) + "; the vertices are " +
                                            std::to_string(base) + " to " + std::to_string(verts - 1 + base));
            if (user[size_t(v)] == f)
                throw std::invalid_argument(FaceLabel(f) + " uses vertex " + std::to_string(v + base) + " twice");
            user[size_t(v)] = f;
        }
    }
    if (at != p.corners.size()) throw std::invalid_argument("corners and degrees do not match");
    if (!p.uvs.empty() && p.uvs.size() != p.corners.size() * 2)
        throw std::invalid_argument("uvs needs one u, v for every face corner");
    for (size_t i = 0; i < p.uvs.size(); ++i)
        if (!(std::fabs(p.uvs[i]) < 1e18)) throw std::invalid_argument("uvs must be finite numbers");
    if (!p.materials.empty() && int(p.materials.size()) != faces)
        throw std::invalid_argument("material_ids needs one ID for every face");
}

inline double Diagonal(const Polygons& p) {
    double lo[3] = {p.points[0], p.points[1], p.points[2]}, hi[3] = {lo[0], lo[1], lo[2]};
    for (size_t i = 0; i < p.points.size(); ++i) {
        lo[i % 3] = std::min(lo[i % 3], p.points[i]);
        hi[i % 3] = std::max(hi[i % 3], p.points[i]);
    }
    return std::sqrt((hi[0] - lo[0]) * (hi[0] - lo[0]) + (hi[1] - lo[1]) * (hi[1] - lo[1]) + (hi[2] - lo[2]) * (hi[2] - lo[2]));
}

// Points within tolerance of an earlier one become that one. A face loses the corners that fall together,
// and goes when fewer than three are left.
inline void Weld(Polygons& p, double tolerance, Report& report) {
    const int verts = p.VertCount();
    const double cell = std::max(tolerance * 16, std::max(Diagonal(p), 1e-6) * 1e-9), reach = tolerance * tolerance;
    std::vector<int> into(size_t(verts), 0), next, cellOf;  // next: earlier kept point of the same cell
    std::vector<double> kept;
    std::vector<int64_t> cells;                             // x, y, z of each cell, its newest point in head
    std::vector<int> head;
    kept.reserve(p.points.size());
    IndexTable table((size_t)verts);
    const auto slot = [&](int64_t x, int64_t y, int64_t z) -> int& {
        return table.At(Mix(uint64_t(x) * 73856093ull ^ Mix(uint64_t(y) * 19349663ull ^ Mix(uint64_t(z)))), [&](int c) {
            const int64_t* at = cells.data() + size_t(c) * 3;
            return at[0] == x && at[1] == y && at[2] == z;
        });
    };
    const auto floorCell = [cell](double v) { return int64_t(std::floor(v / cell)); };
    for (int i = 0; i < verts; ++i) {
        const double* q = p.points.data() + size_t(i) * 3;
        const int64_t own[3] = {floorCell(q[0]), floorCell(q[1]), floorCell(q[2])};
        int64_t lo[3], hi[3];
        for (int a = 0; a < 3; ++a) { lo[a] = floorCell(q[a] - tolerance); hi[a] = floorCell(q[a] + tolerance); }
        int found = -1;
        for (int64_t x = lo[0]; x <= hi[0] && found < 0; ++x)
            for (int64_t y = lo[1]; y <= hi[1] && found < 0; ++y)
                for (int64_t z = lo[2]; z <= hi[2] && found < 0; ++z) {
                    const int c = slot(x, y, z);
                    for (int k = c < 0 ? -1 : head[size_t(c)]; k >= 0; k = next[size_t(k)]) {
                        const double* o = kept.data() + size_t(k) * 3;
                        const double dx = o[0] - q[0], dy = o[1] - q[1], dz = o[2] - q[2];
                        if (dx * dx + dy * dy + dz * dz <= reach) { found = k; break; }
                    }
                }
        if (found < 0) {
            found = int(kept.size() / 3);
            kept.insert(kept.end(), q, q + 3);
            int& c = slot(own[0], own[1], own[2]);
            if (c < 0) {
                c = int(head.size());
                cells.insert(cells.end(), own, own + 3);
                head.push_back(-1);
            }
            next.push_back(head[size_t(c)]);
            head[size_t(c)] = found;
        } else {
            ++report.welded;
        }
        into[size_t(i)] = found;
    }
    p.points.swap(kept);

    std::vector<int> user(size_t(p.VertCount()), -1);
    size_t from = 0, to = 0;
    int out = 0;
    for (int f = 0; f < p.FaceCount(); ++f) {
        const int degree = p.degrees[size_t(f)];
        const size_t start = to;
        for (int k = 0; k < degree; ++k) {
            const int v = into[size_t(p.corners[from + size_t(k)])];
            if (to > start && p.corners[to - 1] == v) continue;
            if (k == degree - 1 && to > start && p.corners[start] == v) continue;
            p.corners[to] = v;
            if (!p.uvs.empty()) {
                p.uvs[to * 2] = p.uvs[(from + size_t(k)) * 2];
                p.uvs[to * 2 + 1] = p.uvs[(from + size_t(k)) * 2 + 1];
            }
            ++to;
        }
        from += size_t(degree);
        if (to - start < 3) {
            to = start;
            ++report.dropped;
            continue;
        }
        // A polygon with a hole walks its slit twice: the second time on points of its own.
        for (size_t k = start; k < to; ++k) {
            const int v = p.corners[k];
            if (user[size_t(v)] != out) { user[size_t(v)] = out; continue; }
            p.corners[k] = p.VertCount();
            const double q[3] = {p.points[size_t(v) * 3], p.points[size_t(v) * 3 + 1], p.points[size_t(v) * 3 + 2]};
            p.points.insert(p.points.end(), q, q + 3);
            user.push_back(out);
        }
        p.degrees[size_t(out)] = int(to - start);
        if (!p.materials.empty()) p.materials[size_t(out)] = p.materials[size_t(f)];
        ++out;
    }
    p.degrees.resize(size_t(out));
    p.corners.resize(to);
    if (!p.uvs.empty()) p.uvs.resize(to * 2);
    if (!p.materials.empty()) p.materials.resize(size_t(out));
    if (!out) throw std::invalid_argument("no face is left after joining points " + std::to_string(tolerance) + " apart");
}

// Finds the two faces at every edge and turns the faces of each part the same way round, the way most of them
// already go. Where more than two faces meet at an edge, split gives the further ones their own vertices;
// without it that is an error, as is a part with only one side.
inline void Connect(Polygons& p, bool split, Report& report) {
    struct Edge { int corner[2] = {-1, -1}; bool same = false, cut = false; int further = -1; };
    const int faces = p.FaceCount();
    const size_t count = p.corners.size();
    std::vector<size_t> start(size_t(faces) + 1, 0);
    std::vector<int> faceOf(count), edgeOf(count);
    for (int f = 0; f < faces; ++f) {
        start[size_t(f) + 1] = start[size_t(f)] + size_t(p.degrees[size_t(f)]);
        std::fill(faceOf.begin() + ptrdiff_t(start[size_t(f)]), faceOf.begin() + ptrdiff_t(start[size_t(f) + 1]), f);
    }
    const auto after = [&](size_t c) { return c + 1 == start[size_t(faceOf[c]) + 1] ? start[size_t(faceOf[c])] : c + 1; };
    std::vector<Edge> edges;
    edges.reserve(count / 2 + 16);
    bool crowded = false;
    {
        IndexTable table(count);
        for (size_t c = 0; c < count; ++c) {
            const int a = p.corners[c], b = p.corners[after(c)];
            int& slot = table.At(Mix((uint64_t(uint32_t(std::min(a, b))) << 32) | uint32_t(std::max(a, b))), [&](int e) {
                const size_t o = size_t(edges[size_t(e)].corner[0]);
                const int oa = p.corners[o], ob = p.corners[after(o)];
                return (oa == a && ob == b) || (oa == b && ob == a);
            });
            int open = -1, last = -1;
            for (int e = slot; e >= 0; e = edges[size_t(e)].further) {
                last = e;
                if (edges[size_t(e)].corner[1] >= 0) continue;
                const bool same = p.corners[size_t(edges[size_t(e)].corner[0])] == a;
                if (open < 0 || !same) open = e;
                if (!same) break;
            }
            if (open >= 0) {
                edges[size_t(open)].corner[1] = int(c);
                edges[size_t(open)].same = p.corners[size_t(edges[size_t(open)].corner[0])] == a;
                edgeOf[c] = open;
                continue;
            }
            if (last >= 0) {
                if (!split)
                    throw std::invalid_argument(
                        FaceLabel(faceOf[c]) + " meets an edge that faces[" + std::to_string(faceOf[size_t(edges[size_t(last)].corner[0])]) +
                        "] and faces[" + std::to_string(faceOf[size_t(edges[size_t(last)].corner[1])]) +
                        "] already share; an edge takes two faces at most. weld=0.001 gives such faces their own vertices");
                crowded = true;
                edges[size_t(last)].further = int(edges.size());
            } else {
                slot = int(edges.size());
            }
            edgeOf[c] = int(edges.size());
            edges.emplace_back();
            edges.back().corner[0] = int(c);
        }
    }

    // One part at a time: which faces go against its first, whether it is closed, the volume it encloses.
    struct Part { double lo[3], hi[3]; bool inward; };
    std::vector<Part> closed;
    std::vector<signed char> turned(size_t(faces), -1);
    std::vector<int> part;
    for (int seed = 0; seed < faces; ++seed) {
        if (turned[size_t(seed)] >= 0) continue;
        part.assign(1, seed);
        turned[size_t(seed)] = 0;
        size_t against = 0;
        bool isClosed = true;
        double volume = 0, size = 0;
        Part box{{1e300, 1e300, 1e300}, {-1e300, -1e300, -1e300}, false};
        const double* o = p.points.data() + size_t(p.corners[start[size_t(seed)]]) * 3;
        for (size_t i = 0; i < part.size(); ++i) {
            const int f = part[i];
            against += turned[size_t(f)] == 1;
            double faceVolume = 0;
            const double* a = p.points.data() + size_t(p.corners[start[size_t(f)]]) * 3;
            for (size_t c = start[size_t(f)]; c < start[size_t(f) + 1]; ++c) {
                const double* b = p.points.data() + size_t(p.corners[c]) * 3;
                const double* d = p.points.data() + size_t(p.corners[after(c)]) * 3;
                faceVolume += (a[0] - o[0]) * ((b[1] - o[1]) * (d[2] - o[2]) - (b[2] - o[2]) * (d[1] - o[1])) +
                              (a[1] - o[1]) * ((b[2] - o[2]) * (d[0] - o[0]) - (b[0] - o[0]) * (d[2] - o[2])) +
                              (a[2] - o[2]) * ((b[0] - o[0]) * (d[1] - o[1]) - (b[1] - o[1]) * (d[0] - o[0]));
                for (int k = 0; k < 3; ++k) { box.lo[k] = std::min(box.lo[k], b[k]); box.hi[k] = std::max(box.hi[k], b[k]); }
                Edge& edge = edges[size_t(edgeOf[c])];
                if (edge.corner[1] < 0) { isClosed = false; ++report.openEdges; continue; }
                const int other = faceOf[size_t(edge.corner[0] == int(c) ? edge.corner[1] : edge.corner[0])];
                const signed char want = (signed char)(turned[size_t(f)] ^ (edge.same ? 1 : 0));
                if (turned[size_t(other)] < 0) {
                    turned[size_t(other)] = want;
                    part.push_back(other);
                } else if (turned[size_t(other)] != want) {
                    if (!split)
                        throw std::invalid_argument(FaceLabel(f) + " and " + FaceLabel(other) + " cannot both face outward: the "
                                                    "faces between them join up with a twist. weld=0.001 cuts the mesh there");
                    // Cut: the second face keeps an edge of its own.
                    const int moved = edge.corner[1];
                    edge.corner[1] = -1;
                    edge.cut = true;
                    edgeOf[size_t(moved)] = int(edges.size());
                    Edge own;
                    own.corner[0] = moved;
                    edges.push_back(own);
                    crowded = true;
                    isClosed = false;
                    report.openEdges += 2;
                }
            }
            volume += turned[size_t(f)] ? -faceVolume : faceVolume;
            size += std::fabs(faceVolume);
        }
        const bool invert = against * 2 > part.size();
        for (const int f : part) {
            if (invert) turned[size_t(f)] ^= 1;
            report.flipped += turned[size_t(f)];
        }
        if (isClosed && std::fabs(volume) > size * 1e-6) {
            box.inward = (invert ? -volume : volume) < 0;
            closed.push_back(box);
        }
    }
    // A closed part that looks inside is the wall of a hollow when it lies in one that looks out.
    std::vector<const Part*> outward, inward;
    for (const Part& c : closed) (c.inward ? inward : outward).push_back(&c);
    if (inward.size() * outward.size() <= 4000000)
        for (const Part* c : inward)
            report.inward += std::none_of(outward.begin(), outward.end(), [c](const Part* o) {
                for (int k = 0; k < 3; ++k) if (o->lo[k] > c->lo[k] || o->hi[k] < c->hi[k]) return false;
                return true;
            });

    if (crowded) {
        // Corners that share an edge at a vertex stay together; every further group there gets its own copy.
        std::vector<int> root(count);
        for (size_t c = 0; c < count; ++c) root[c] = int(c);
        const auto find = [&](int c) {
            while (root[size_t(c)] != c) c = root[size_t(c)] = root[size_t(root[size_t(c)])];
            return c;
        };
        for (const Edge& e : edges) {
            if (e.corner[1] < 0) continue;
            const size_t a = size_t(e.corner[0]), b = size_t(e.corner[1]);
            const size_t a1 = after(a), b1 = after(b);
            root[size_t(find(int(a)))] = find(int(e.same ? b : b1));
            root[size_t(find(int(a1)))] = find(int(e.same ? b1 : b));
        }
        std::vector<char> meets(size_t(p.VertCount()), 0);  // only where faces crowd: a point two parts share stays one
        for (const Edge& e : edges)
            if (e.further >= 0 || e.cut)
                for (const size_t c : {size_t(e.corner[0]), after(size_t(e.corner[0]))}) meets[size_t(p.corners[c])] = 1;
        std::vector<int> owner(size_t(p.VertCount()), -1), copy(count, -1), was(p.corners);
        for (size_t c = 0; c < count; ++c) {
            const int v = was[c], group = find(int(c));
            if (!meets[size_t(v)]) continue;
            if (owner[size_t(v)] < 0) owner[size_t(v)] = group;
            if (owner[size_t(v)] == group) continue;
            if (copy[size_t(group)] < 0) {
                copy[size_t(group)] = p.VertCount();
                const double q[3] = {p.points[size_t(v) * 3], p.points[size_t(v) * 3 + 1], p.points[size_t(v) * 3 + 2]};
                p.points.insert(p.points.end(), q, q + 3);
            }
            p.corners[c] = copy[size_t(group)];
        }
    }

    for (int f = 0; f < faces; ++f) {
        if (!turned[size_t(f)]) continue;
        const size_t s = start[size_t(f)], e = start[size_t(f) + 1];
        std::reverse(p.corners.begin() + ptrdiff_t(s), p.corners.begin() + ptrdiff_t(e));
        for (size_t i = s, j = e - 1; !p.uvs.empty() && i < j; ++i, --j) {
            std::swap(p.uvs[i * 2], p.uvs[j * 2]);
            std::swap(p.uvs[i * 2 + 1], p.uvs[j * 2 + 1]);
        }
    }
    std::vector<char> used(size_t(p.VertCount()), 0);
    for (const int v : p.corners) used[size_t(v)] = 1;
    report.loose = int(std::count(used.begin(), used.end(), char(0)));
}

// Real-size texture coordinates: each face seen from the axis it faces most, one repeat every size units.
inline void BoxUVs(Polygons& p, double size) {
    p.uvs.resize(p.corners.size() * 2);
    size_t at = 0;
    for (const int degree : p.degrees) {
        double n[3] = {0, 0, 0};
        for (int k = 0; k < degree; ++k) {
            const double* a = p.points.data() + size_t(p.corners[at + size_t(k)]) * 3;
            const double* b = p.points.data() + size_t(p.corners[at + size_t((k + 1) % degree)]) * 3;
            n[0] += (a[1] - b[1]) * (a[2] + b[2]);
            n[1] += (a[2] - b[2]) * (a[0] + b[0]);
            n[2] += (a[0] - b[0]) * (a[1] + b[1]);
        }
        const double x = std::fabs(n[0]), y = std::fabs(n[1]), z = std::fabs(n[2]);
        const int axis = z >= x * 0.999 && z >= y * 0.999 ? 2 : (x >= y ? 0 : 1);
        const int u = axis == 0 ? 1 : 0, v = axis == 2 ? 1 : 2;
        const double mirror = (axis == 1 ? n[1] > 0 : n[axis] < 0) ? -1.0 : 1.0;
        for (int k = 0; k < degree; ++k, ++at) {
            const double* a = p.points.data() + size_t(p.corners[at]) * 3;
            p.uvs[at * 2] = mirror * a[u] / size;
            p.uvs[at * 2 + 1] = a[v] / size;
        }
    }
}

// One map vertex for every distinct u, v at a vertex: the unwrap is joined where it is continuous.
inline void MapVerts(const Polygons& p, std::vector<float>& coords, std::vector<int>& mapped) {
    IndexTable table(p.corners.size());
    std::vector<int> vertOf;
    coords.clear();
    mapped.resize(p.corners.size());
    for (size_t c = 0; c < p.corners.size(); ++c) {
        const float uv[2] = {float(p.uvs[c * 2]) + 0.0f, float(p.uvs[c * 2 + 1]) + 0.0f};
        uint64_t bits;
        std::memcpy(&bits, uv, sizeof bits);
        const int vert = p.corners[c];
        int& slot = table.At(Mix(bits ^ Mix(uint64_t(uint32_t(vert)))), [&](int i) {
            return vertOf[size_t(i)] == vert && coords[size_t(i) * 2] == uv[0] && coords[size_t(i) * 2 + 1] == uv[1];
        });
        if (slot < 0) {
            slot = int(vertOf.size());
            vertOf.push_back(vert);
            coords.insert(coords.end(), uv, uv + 2);
        }
        mapped[c] = slot;
    }
}

}  // namespace PolyTopology
