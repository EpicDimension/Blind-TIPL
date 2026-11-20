#ifndef PID_D0_HPP
#define PID_D0_HPP
#include <gmp.h>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include <unordered_map>
extern "C" {
#include "pid.h"
}

namespace d0 {
/* Nonnegative arbitrary precision integers. No gmpxx dependency. */
struct Z {
    mpz_t v;
    Z(); explicit Z(unsigned long); explicit Z(const std::string&);
    Z(const Z&); Z(Z&&) noexcept; ~Z();
    Z& operator=(const Z&); Z& operator=(Z&&) noexcept;
    std::string str() const;
};
using Vector = std::vector<Z>;
/* Shared support storage; numeric delay coordinates never enter these masks. */
struct SupportCycle {Vector states;};
struct SupportNode {Z successor;std::size_t distance=0,phase=0;std::shared_ptr<SupportCycle> cycle;};
struct SupportGraph {
    std::unordered_map<std::string,SupportNode> nodes;
    std::unordered_map<std::size_t,std::unordered_map<std::string,std::size_t>> zero_times;
};
struct Matrix {
    std::size_t n = 0; Vector a;
    /* Internal immutable-matrix profile; Engine rebuilds it for caller input. */
    mutable bool profiled = false, fits64 = false;
    mutable std::uint64_t maximum = 0;
    mutable std::size_t max_bits = 0, total_bits = 0;
    mutable std::vector<std::size_t> offsets, columns;
    mutable std::vector<std::uint64_t> small;
};
struct Route {
    std::vector<Z> states, cycle;
    std::size_t prefix = 0, phase = 0;
};
struct Prepared {
    bool guarded = false;
    std::size_t id = 0, width = 0, matrix_id = 0, support_id = 0;
    std::vector<std::size_t> active;
    Matrix matrix;
    std::vector<Z> support;
};
struct Evaluation {
    Vector values;
    Z steps;
    bool terminated = false, has_first_zero = false;
    std::size_t first_zero = 0;
};
enum class Family { uniform, guarded, pending_delta, pending_call };
struct Component {
    std::size_t word_id = 0, prepared_id = static_cast<std::size_t>(-1);
    std::size_t deltas = 0, calls = 0, direct_calls = 0;
    Family family = Family::uniform;
    bool supported = false, nonrenewable = false, finitely_replenished = false;
    std::vector<std::size_t> map, owned, parameters, owned_local, parameters_local;
};
struct Analysis {
    std::size_t id = 0, width = 0;
    bool complete = true, available = true;
    std::vector<std::size_t> readonly;
    std::vector<Component> components;
};
struct Projection { std::size_t width=0; bool complete=false; Z steps; std::vector<std::size_t> indices; Vector values; };
struct ExactEvaluation { Vector values; Z steps, first_zero; bool terminated=false, has_first_zero=false; };
enum class BoundedStatus { found, up_to, never };
struct BoundedZero { BoundedStatus status=BoundedStatus::up_to; Z steps; };
struct ProjectionEvaluation { Projection projection; Z first_zero; bool terminated=false, has_first_zero=false; };
struct ChildAnalysis {Analysis analysis;std::vector<std::size_t> map;pid_row header={};};
struct ProgramRequest {Z pid;pid_limits limits{};};
enum class RecoveryKind { analysis, word, prepared, matrix, support, guarded_word_prepared };
struct RecoveryId {RecoveryKind kind;std::size_t id;};
struct RecoveryCheckpoint {
    std::string changes;
    std::vector<RecoveryId> ids;
    std::size_t bytes=0;
    bool journal_full=false;
};
struct ServiceCheckpoint {
    std::size_t bytes=0;
    bool written=false, full=false;
};
enum class ResolveSource { ram, sqlite, cooked };
struct ConsoleCacheStats {
    std::size_t checkpoints=0, empty_checkpoints=0, full_checkpoints=0;
    std::size_t objects_visited=0, facts_visited=0, memory_walks=0, guard_memory_walks=0;
    std::size_t ledger_validations=0, ledger_reuses=0;
};
struct ActivitySupply {bool infinite=false;Z pass;std::size_t pc=static_cast<std::size_t>(-1);};
struct Stats {
    std::size_t handles = 0, matrices = 0, supports = 0, nodes = 0;
    std::size_t successor_computations = 0, matrix_products = 0;
    std::size_t power_hits = 0, power_misses = 0;
    std::size_t compiles = 0, cook_hits = 0;
    std::size_t guarded_programs = 0, symbolic_states = 0, symbolic_advances = 0;
    std::size_t words = 0, recipes = 0, analysis_hits = 0, analyses = 0;
    std::size_t word_hits = 0, word_compiles = 0;
    std::size_t child_hits = 0, child_analyses = 0, child_body_hits = 0;
    std::size_t event_plans = 0, event_searches = 0, event_hits = 0;
    std::size_t event_cache_hits = 0;
    std::size_t observations = 0, observation_hits = 0;
    std::size_t finite_plans = 0, finite_hits = 0, finite_observations = 0, finite_links = 0, finite_prefixes = 0, finite_supplies = 0;
    std::size_t transient_plans = 0, transient_rows = 0, finite_fusions = 0, finite_zeros = 0, gather_graphs = 0;
    std::size_t finite_delta_plans = 0, finite_delta_hits = 0, finite_delta_observations = 0, finite_delta_projections = 0, finite_delta_operators = 0, finite_delta_endpoints = 0;
    std::size_t resources = 0, resource_nodes = 0, resource_operators = 0, reductions = 0, reduction_modes = 0;
    std::size_t generic_plans = 0, generic_regions = 0, generic_cache_bytes = 0;
    std::size_t generic_ledger_nodes = 0, generic_ledger_bytes = 0;
    std::size_t dynamic_queries = 0, dynamic_jumps = 0, dynamic_proofs = 0;
};
// An established cache record violates its data encoding or a required relation.
class InvalidCacheData : public std::invalid_argument {
public:
    using std::invalid_argument::invalid_argument;
};

class SqliteWriteDenied : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

class SqliteCheckpointBlocked : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

class SqliteWindow {
    struct Impl;
    std::unique_ptr<Impl> impl;
    friend class Engine;
public:
    // wal_full is opt-in for a database whose clients use a patched SQLite.
    enum class Mode { keep, wal_full };
    explicit SqliteWindow(const std::string& path,Mode mode=Mode::keep);
    ~SqliteWindow();
    SqliteWindow(const SqliteWindow&) = delete;
    SqliteWindow& operator=(const SqliteWindow&) = delete;
    static bool wal_full_available() noexcept;
    void close();
    void finish_batch_pid(bool final=false);
    void retry_write() noexcept;
    std::size_t retained_bytes()const noexcept;
};
// A worker-local SQLite image. An empty path holds the image entirely in RAM.
// Only an in-memory image emits deltas for external retention.
class RecoveryCache {
    struct Impl;
    std::unique_ptr<Impl> impl;
    friend class Engine;
public:
    explicit RecoveryCache(const std::string& path={});
    ~RecoveryCache();
    RecoveryCache(const RecoveryCache&) = delete;
    RecoveryCache& operator=(const RecoveryCache&) = delete;
    static bool available() noexcept;
    void replay(std::string_view changes);
    void save_base(const std::string& path);
    void restore_base(const std::string& path);
    std::size_t retained_bytes() const noexcept;
};
struct EngineMemoryProfile {
    std::size_t retained=0, instruction_rows=0, hierarchy_events=0, recipes=0, indexes=0, activities=0;
};
class Engine {
    struct Impl;
    struct Checkpoint;
    struct GuardImage;
    std::unique_ptr<Impl> impl;
    std::size_t prepare_word(std::size_t);
    Vector apply_short_d0_parts(std::size_t, const Vector&, mpz_srcptr);
    // Internal dates also accept states derived by a proof after validating
    // the original input at the public entry point.
    bool first_zero_known_from_state(std::size_t, const Vector&, std::size_t, Z&);
    BoundedZero first_zero_known_until_from_state(std::size_t, const Vector&, mpz_srcptr, std::size_t);
    std::size_t load_impl(const std::string&,const std::vector<ProgramRequest>*,bool learned,
                          bool accept_empty=false,const Engine* proof_source=nullptr,SqliteWindow* window=nullptr,
                          std::unique_ptr<GuardImage>* guard_image=nullptr,RecoveryCache* recovery=nullptr,
                          std::vector<RecoveryId>* recovery_ids=nullptr);
    void write_checkpoint(Checkpoint&,const std::vector<std::string>* keys,bool write_ledger=true,
                          std::vector<RecoveryId>* recovery_ids=nullptr) const;
    void write_console_checkpoint(Checkpoint&,const std::string& key,unsigned bindings,
                                  std::vector<RecoveryId>* recovery_ids=nullptr,bool service=false) const;
    Stats own_stats() const;
    std::size_t own_retained_bytes(bool seed_guards=false,EngineMemoryProfile* profile=nullptr) const;
public:
    Engine(); ~Engine();
    Engine(const Engine&) = delete;
    Engine& operator=(const Engine&) = delete;
    bool empty() const noexcept;
    void swap(Engine&) noexcept;
    Prepared cook(mpz_srcptr pid, const pid_limits* limits = nullptr);
    Prepared from_matrix(const Matrix&);
    Prepared describe(std::size_t) const;
    Analysis analyze(mpz_srcptr pid, const pid_limits* limits = nullptr);
    Analysis resolve(mpz_srcptr pid,const pid_limits* limits,const std::string& path,
                     bool learned=true,ResolveSource* source=nullptr,SqliteWindow* window=nullptr);
    Analysis describe_analysis(std::size_t) const;
    std::size_t hierarchy_workers() const noexcept;
    void set_hierarchy_workers(std::size_t workers);
    Projection apply_d0(std::size_t, const Vector&, mpz_srcptr steps);
    Projection apply_known(std::size_t, const Vector&, mpz_srcptr steps);
    Vector apply_analyzed(std::size_t, const Vector&, mpz_srcptr steps);
    Z mask_after_analyzed(std::size_t, mpz_srcptr mask, mpz_srcptr steps);
    ChildAnalysis child(std::size_t, std::size_t part, std::size_t call);
    std::size_t prepare_children(std::size_t, std::size_t max_links);
    bool first_zero_analyzed(std::size_t, mpz_srcptr mask, std::size_t variable, std::size_t& step);
    bool first_zero_analyzed_exact(std::size_t, mpz_srcptr mask, std::size_t variable, Z& step);
    ExactEvaluation evaluate_analyzed(std::size_t, const Vector&, mpz_srcptr steps, std::size_t stop_variable);
    ProjectionEvaluation evaluate_known(std::size_t, const Vector&, mpz_srcptr steps, std::size_t stop_variable);
    bool first_zero_known(std::size_t, const Vector&, std::size_t variable, Z& step);
    BoundedZero first_zero_known_until(std::size_t, const Vector&, mpz_srcptr steps, std::size_t variable);
    /* nullopt means no global proof; a value is FOUND or proved NEVER. */
    std::optional<BoundedZero> first_zero_global(std::size_t, const Vector&, std::size_t variable);
    bool first_event(std::size_t word, mpz_srcptr mask, Z& delay, std::size_t& pc, mpz_srcptr horizon=nullptr);
    std::vector<std::size_t> finite_delta_rows(std::size_t word) const;
    std::vector<std::size_t> finite_delta_projection(std::size_t word) const;
    bool finite_event(std::size_t word, mpz_srcptr mask, Z& delay, std::size_t& pc, mpz_srcptr horizon=nullptr);
    bool supply_finite(std::size_t word, std::size_t variable);
    bool last_supply(std::size_t word, mpz_srcptr mask, std::size_t variable, Z& pass, std::size_t& pc);
    /* Optional queries require an already populated original D0 trajectory. */
    ActivitySupply activity_supply(std::size_t word, mpz_srcptr mask, std::size_t variable);
    Z activity_cycle(std::size_t word, mpz_srcptr mask);
    std::vector<std::size_t> finite_activity_rows(std::size_t word) const;
    Vector apply(std::size_t, const Vector&, mpz_srcptr steps);
    Matrix power(std::size_t, mpz_srcptr steps);
    Matrix matrix_for(std::size_t, mpz_srcptr mask);
    Matrix power_for(std::size_t, mpz_srcptr mask, mpz_srcptr steps);
    Matrix initial_matrix(std::size_t, mpz_srcptr mask);
    Matrix cycle_matrix(std::size_t, mpz_srcptr mask);
    Route trajectory(std::size_t, mpz_srcptr mask);
    Z mask_after(std::size_t, mpz_srcptr mask, mpz_srcptr steps);
    bool first_zero(std::size_t, mpz_srcptr mask, std::size_t variable,
                    std::size_t& step);
    bool first_zero_exact(std::size_t, mpz_srcptr mask, std::size_t variable, Z& step);
    Evaluation evaluate(std::size_t, const Vector&, mpz_srcptr steps,
                        std::size_t stop_variable);
    ExactEvaluation evaluate_exact(std::size_t, const Vector&, mpz_srcptr steps, std::size_t stop_variable);
    Stats stats() const;
    Stats stats_for(std::size_t analysis) const;
    // Estimated retained object storage and occupied GMP limbs, excluding SQLite.
    std::size_t retained_bytes() const;
    EngineMemoryProfile memory_profile() const;
    void track_console_cache(bool persist);
    void require_console_checkpoint();
    std::size_t console_retained_bytes();
    ConsoleCacheStats console_cache_stats() const noexcept;
    // Cheap check for the active root after its binding has been checkpointed.
    bool console_checkpoint_pending() const noexcept;
    void track_recovery_cache(bool preserve_guard_preparation=false);
    RecoveryCheckpoint checkpoint_recovery(RecoveryCache&,const std::vector<RecoveryId>& ids,
                                           std::size_t remaining_bytes,bool capture_changes=true);
    RecoveryCheckpoint checkpoint_recovery_for(RecoveryCache&,mpz_srcptr pid,const pid_limits* limits,
                                               std::size_t remaining_bytes);
    std::vector<RecoveryId> restore_recovery(RecoveryCache&,std::vector<RecoveryId> ids,
                                             bool preserve_guard_preparation=false);
    std::size_t checkpoint_console(const std::string& path,const ProgramRequest& program,
                                   SqliteWindow* window=nullptr);
    void save(const std::string& path) const;
    // Persist confirmed facts recorded since the last service checkpoint.
    ServiceCheckpoint checkpoint_service(const std::string& path);
    // Merge selected PID sessions in one transaction; return changed logical payload bytes.
    std::size_t save_selected(const std::string& path,const std::vector<ProgramRequest>& programs,
                              SqliteWindow* window=nullptr) const;
    void load(const std::string& path);
    // Load requested exact PID/limit bindings into an empty engine and return the number found.
    // Learned loads include reachable cache facts and the ledger for retained generic plans.
    std::size_t load_selected(const std::string& path,const std::vector<ProgramRequest>& programs,
                              bool learned=false,SqliteWindow* window=nullptr);
};
}
#endif
