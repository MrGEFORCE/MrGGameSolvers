#ifndef SHENZHEN_SOLVER_API_H
#define SHENZHEN_SOLVER_API_H

#include <stdint.h>

#ifdef _WIN32
#ifdef SHENZHEN_SOLVER_EXPORTS
#define SHENZHEN_API __declspec(dllexport)
#else
#define SHENZHEN_API __declspec(dllimport)
#endif
#define SHENZHEN_CALL __cdecl
#else
#define SHENZHEN_API
#define SHENZHEN_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

enum ShenzhenStatus {
    SHENZHEN_SOLVED = 0,
    SHENZHEN_NO_SOLUTION = 1,
    SHENZHEN_TIMED_OUT = 2,
    SHENZHEN_CANCELLED = 3,
    SHENZHEN_INVALID_INPUT = 4,
    SHENZHEN_ERROR = 5,
    SHENZHEN_MEMORY_LIMIT = 6
};

typedef int (SHENZHEN_CALL *ShenzhenCancel)(void* context);

typedef struct ShenzhenResult {
    char* text;
    double elapsed_ms;
} ShenzhenResult;

typedef struct ShenzhenMetrics {
    uint64_t hash_entries;
    uint64_t peak_memory_bytes;
    uint64_t memory_budget_bytes;
    uint32_t max_depth;
    uint32_t workers;
} ShenzhenMetrics;

typedef struct ShenzhenPlanMetrics {
    double first_solution_ms;
    double refinement_ms;
    uint32_t saved_moves;
} ShenzhenPlanMetrics;

typedef struct ShenzhenSearchDetails {
    uint64_t first_peak_memory_bytes;
    uint64_t refinement_peak_memory_bytes;
    uint32_t refinement_max_depth;
    uint32_t refinement_solutions;
} ShenzhenSearchDetails;

typedef struct ShenzhenFoundSolution {
    uint64_t hash_entries;
    uint64_t peak_memory_bytes;
    double elapsed_ms;
    uint32_t steps;
} ShenzhenFoundSolution;

enum ShenzhenExhaustedPhase {
    SHENZHEN_EXHAUSTED_NONE = 0,
    SHENZHEN_EXHAUSTED_FIRST = 1,
    SHENZHEN_EXHAUSTED_REFINEMENT = 2
};

typedef struct ShenzhenSearchTrace {
    ShenzhenFoundSolution* solutions;
    uint32_t count;
    uint32_t exhausted_phase;
} ShenzhenSearchTrace;

/* board is the NUL-terminated input.txt text. Zero timeout disables the deadline.
 * cancel may be NULL. A nonzero callback result interrupts the search.
 * elapsed_ms measures the search. Read text according to the returned status
 * and release any non-NULL result text with shenzhen_free. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result);
/* Metrics describe this search. Memory is the sampled per-solve host commit peak.
 * The caller owns the optional metrics structure. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_metrics(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics);
/* Both metrics outputs are optional. A duration of -1 indicates that its
 * phase did not produce a first solution or did not run, respectively.
 * refinement_ms includes unsuccessful attempts. saved_moves compares the
 * returned solution to the first solution. The total deadline covers both phases. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_plan_metrics(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics);
/* Host memory peaks are sampled independently within each phase.
 * refinement_solutions counts complete paths that improved the best known
 * route. Details are optional and refinement fields apply only if it ran. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_search_details(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details);
/* refinement_hash_entries is the final size of the shared refinement table. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_refinement_hash(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries);
/* Entries follow discovery order and each improves on the previous route.
 * Hash entries accumulate across searches. Free trace->solutions with shenzhen_free. */
SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_trace(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries, ShenzhenSearchTrace* trace);
enum ShenzhenBackend {
    SHENZHEN_BACKEND_CPU = 0,
    SHENZHEN_BACKEND_CUDA_HYBRID = 1
};

enum ShenzhenMemoryPreset {
    SHENZHEN_MEM_PERF = 0,
    SHENZHEN_MEM_LOW = 1
};

typedef struct ShenzhenSolveOptions {
    uint32_t struct_size;       /* Set to sizeof(ShenzhenSolveOptions). */
    uint32_t backend;
    uint32_t memory_preset;
    uint32_t handoff_frontier;  /* Zero selects the production threshold. */
    uint32_t handoff_expanded;  /* Zero selects the production threshold. */
    uint32_t refinement_cap_ms; /* Zero = 2000 ms. UINT32_MAX uses only the overall deadline. */
} ShenzhenSolveOptions;

typedef struct ShenzhenCudaInfo {
    uint32_t available;
    uint32_t compute_major;
    uint32_t compute_minor;
    uint64_t total_vram_bytes;
    uint64_t free_vram_bytes;
    char device_name[128];
    char reason[128];
} ShenzhenCudaInfo;

typedef struct ShenzhenHybridStats {
    uint32_t used_gpu;          /* An actual CPU-to-GPU handoff. */
    uint32_t gpu_fallback;      /* A GPU attempt failed and CPU handled the remaining proof. */
    double cpu_pre_handoff_ms;
    double handoff_transfer_ms;
    double gpu_search_ms;
    uint64_t gpu_hash_entries;
    uint64_t gpu_vram_bytes;
    double gpu_max_kernel_ms;   /* Longest on-device interval of a measured kernel. */
} ShenzhenHybridStats;

SHENZHEN_API int SHENZHEN_CALL shenzhen_cuda_probe(ShenzhenCudaInfo* info);
SHENZHEN_API int SHENZHEN_CALL shenzhen_cuda_warmup(void);
SHENZHEN_API void SHENZHEN_CALL shenzhen_cuda_shutdown(void);

SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_options(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, const ShenzhenSolveOptions* options,
    ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries, ShenzhenSearchTrace* trace,
    ShenzhenHybridStats* hybrid_stats);

/* Hard cap for the short-route phase, before applying the overall deadline. */
SHENZHEN_API uint32_t SHENZHEN_CALL shenzhen_refinement_cap_ms(void);
SHENZHEN_API void SHENZHEN_CALL shenzhen_free(char* text);

#ifdef __cplusplus
}
#endif
#endif
