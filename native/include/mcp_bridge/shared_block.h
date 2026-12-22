#pragma once
// Arrays passed between the tools and the bridge as one block of named shared memory instead of JSON numbers.
// The caller names the block in its request and keeps it until the reply; Windows frees it with the last handle.

#include <windows.h>

#include <atomic>
#include <cstring>
#include <stdexcept>
#include <string>

class SharedBlock {
public:
    // A new block of this many bytes.
    explicit SharedBlock(size_t bytes) : bytes_(bytes) {
        static std::atomic<unsigned> counter{0};
        name_ = "mcp-block-" + std::to_string(GetCurrentProcessId()) + "-" + std::to_string(GetTickCount64()) + "-" +
                std::to_string(++counter);
        const unsigned long long size = bytes ? bytes : 1;
        handle_ = CreateFileMappingA(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, DWORD(size >> 32), DWORD(size), name_.c_str());
        if (handle_) data_ = static_cast<char*>(MapViewOfFile(handle_, FILE_MAP_WRITE, 0, 0, 0));
        if (!data_) { Close(); throw std::runtime_error("Windows refused " + std::to_string(size) + " bytes of shared memory"); }
    }
    // The block a request names.
    explicit SharedBlock(const std::string& name) : name_(name) {
        handle_ = OpenFileMappingA(FILE_MAP_READ, FALSE, name.c_str());
        if (handle_) data_ = static_cast<char*>(MapViewOfFile(handle_, FILE_MAP_READ, 0, 0, 0));
        MEMORY_BASIC_INFORMATION info{};
        if (data_ && VirtualQuery(data_, &info, sizeof info)) bytes_ = info.RegionSize;
        if (!bytes_) { Close(); throw std::runtime_error("The caller of this request is gone; nothing was done"); }
    }
    ~SharedBlock() { Close(); }
    SharedBlock(const SharedBlock&) = delete;
    SharedBlock& operator=(const SharedBlock&) = delete;

    const std::string& Name() const { return name_; }

    template <typename T>
    void Write(size_t offset, const T* values, size_t count) {
        if (count) std::memcpy(data_ + offset, values, count * sizeof(T));
    }
    // count values of T at offset, or false when the block does not hold them.
    template <typename T, typename List>
    bool Read(size_t offset, size_t count, List& out) const {
        if (offset > bytes_ || count > (bytes_ - offset) / sizeof(T)) return false;
        out.resize(count);
        if (count) std::memcpy(out.data(), data_ + offset, count * sizeof(T));
        return true;
    }

private:
    void Close() {
        if (data_) UnmapViewOfFile(data_);
        if (handle_) CloseHandle(handle_);
        data_ = nullptr;
        handle_ = nullptr;
    }
    std::string name_;
    HANDLE handle_ = nullptr;
    char* data_ = nullptr;
    size_t bytes_ = 0;
};
