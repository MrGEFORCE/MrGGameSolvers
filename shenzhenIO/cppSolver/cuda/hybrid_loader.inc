#include "single_prover_api.h"

namespace {

std::atomic<decltype(&scuda_pool_commit_bytes)> pool_commit_reader{nullptr};

struct CudaCompanion {
    decltype(&scuda_probe) probe = nullptr;
    decltype(&scuda_warmup) warmup = nullptr;
    decltype(&scuda_prove_from_handoff) prove = nullptr;
    decltype(&scuda_shutdown) shutdown = nullptr;

    CudaCompanion() {
#ifdef _WIN32
        HMODULE self{};
        if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                                GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                                reinterpret_cast<LPCWSTR>(&shenzhen_cuda_probe), &self)) return;
        wchar_t filename[32768];
        const auto length = GetModuleFileNameW(self, filename, 32768);
        if (!length || length >= 32768) return;
        std::wstring path(filename, length);
        const auto slash = path.find_last_of(L"\\/");
        if (slash == std::wstring::npos) return;
        path.resize(slash + 1);
        path += L"shenzhen_cuda_prover.dll";
        const auto module = LoadLibraryW(path.c_str());
        if (!module) return;
        probe = reinterpret_cast<decltype(probe)>(GetProcAddress(module, "scuda_probe"));
        warmup = reinterpret_cast<decltype(warmup)>(GetProcAddress(module, "scuda_warmup"));
        prove = reinterpret_cast<decltype(prove)>(GetProcAddress(module, "scuda_prove_from_handoff"));
        shutdown = reinterpret_cast<decltype(shutdown)>(GetProcAddress(module, "scuda_shutdown"));
        if (!(probe && warmup && prove && shutdown)) {
            FreeLibrary(module);
            probe = nullptr;
            warmup = nullptr;
            prove = nullptr;
            shutdown = nullptr;
        } else {
            pool_commit_reader.store(reinterpret_cast<decltype(&scuda_pool_commit_bytes)>(
                GetProcAddress(module, "scuda_pool_commit_bytes")), std::memory_order_release);
        }
#endif
    }
};

CudaCompanion& cuda_companion() {
    static CudaCompanion companion;
    return companion;
}

uint64_t cuda_wddm_commit_bytes() noexcept {
    const auto read = pool_commit_reader.load(std::memory_order_acquire);
    return read ? read() : 0;
}

} // namespace
