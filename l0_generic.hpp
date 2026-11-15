#ifndef PID_L0_GENERIC_HPP
#define PID_L0_GENERIC_HPP
#include "d0.hpp"
#include <array>
#include <limits>
#include <optional>

/* Finite-horizon L0 evaluator.  This is deliberately separate from
   Analysis.complete: availability of a literal fallback is not a proof of
   accelerated or unlimited termination coverage. */
namespace d0 { namespace l0 {
enum class Status { found, up_to, never };
enum class ProofKind { none, total_flow, core_bounded, rate_flow, ladder_flow };
struct Limits {
    bool uint64_tier = true, accelerate = true;
    std::size_t matrix_width = 64, regions = 512;
    std::size_t cache_bytes = 65536, matrix_cells = 4096, work = 65536;
    std::size_t coefficient_bits = 2048, power_bits = 1048576;
    std::size_t cycle_states = 256;
    unsigned long probe_after = 16;
    bool dynamic = true;
};
struct Statistics {
    std::size_t literal_passes=0, row_visits=0, promotions=0;
    std::size_t probe_literal_passes=0, probe_bounded_passes=0, probe_row_visits=0, probe_promotions=0;
    std::size_t region_compiles=0, region_hits=0, clock_failures=0;
    std::size_t clock_checks=0, clock_rejection_hits=0, negative_clock_bytes=0;
    std::size_t matrix_products=0, cycle_hits=0, bounded_passes=0;
    std::size_t cache_regions=0, cache_bytes=0;
    std::size_t calendar_records=0, calendar_hits=0, calendar_steps=0;
    std::size_t calendar_words=0, calendar_orbits=0, calendar_proofs=0;
    std::size_t dynamic_queries=0, dynamic_jumps=0, dynamic_proofs=0;
    Z jumped_passes, probe_jumped_passes;
};
struct Result {
    Vector values;
    Z steps, first_zero;
    bool terminated=false;
    Status status=Status::up_to;
};
struct Zero {
    Status status=Status::up_to;
    Z steps;
    ProofKind certificate=ProofKind::none;
};
struct Certificate {
    ProofKind kind=ProofKind::none;
    Vector weights;
    Vector weights2;
};
struct ProofTail;
class Ledger {
    struct Impl;
    std::shared_ptr<Impl> impl;
    void restore_state(const std::string&,bool verify,const Impl* prior=nullptr,ProofTail* tail=nullptr);
    std::string export_proofs(bool include_base,std::size_t since)const;
    friend class Program;
public:
    explicit Ledger(std::size_t max_nodes=65536,std::size_t max_bytes=8u<<20);
    bool reserve(std::size_t nodes,std::size_t bytes);
    std::size_t nodes()const;
    std::size_t bytes()const;
    std::size_t rejected_clock_bytes()const;
    std::size_t max_nodes()const;
    std::size_t max_bytes()const;
    std::size_t base_bytes()const;
    bool has_shared_base()const;
    std::size_t local_proof_count()const;
    std::string export_local_state(std::size_t since=0)const;
    static std::shared_ptr<const Ledger> validated_base(const std::string& data,
                                                        std::size_t max_nodes,std::size_t max_bytes,
                                                        const Ledger* prior=nullptr);
    std::shared_ptr<Ledger> mount()const;
    std::string export_state()const;
    void import_state(const std::string&);
    static std::string merge_states(const std::string&,const std::string&);
};
class Program {
    struct Impl;
    std::shared_ptr<Impl> impl;
    void import_state_unchecked(const std::string&);
    std::optional<Zero> first_zero_global_impl(const Vector&,std::size_t,bool);
public:
    Program(std::size_t width,const std::vector<pid_row>&,const Limits& = Limits(),
            std::shared_ptr<Ledger> = nullptr);
    std::size_t width() const;
    const std::vector<pid_row>& rows() const;
    Result evaluate(const Vector&,mpz_srcptr horizon,
                    std::optional<std::size_t> stop=std::nullopt);
    Zero first_zero(const Vector&,mpz_srcptr horizon,std::size_t variable);
    /* An unlimited decision is available for a certified finite quotient
       or a linear control calendar. nullopt means no global certificate. */
    std::optional<Zero> first_zero_global(const Vector&,std::size_t variable);
    /* Imported certificates are always checked against the original rows.
       A total-flow certificate decreases by >=q on every delta; a core
       certificate is nonincreasing and positive on every consumed variable. */
    bool set_certificate(const Certificate&);
    Certificate certificate() const;
    bool prepare_flat();
    bool flat_available()const;
    bool prepare_linear(unsigned depth=0);
    unsigned linear_depth()const;
    bool prepare_phase(unsigned kind=0);
    unsigned phase_kind()const;
    bool prepare_extended(unsigned depth=0,unsigned kind=2);
    unsigned extended_depth(unsigned kind)const;
    /* Stage 0 tries the reader recipes in priority order. Returns 1 for an
       affine calendar, 2 for a quadratic one, 3 for a global date, or 0. */
    unsigned prepare_next(unsigned stage=0,unsigned depth=0);
    unsigned next_stage()const;
    unsigned next_depth()const;
    /* Prepare just the selected immutable-guard branch. Returns 1 when
       it has a full state recipe, 3 for dates only, or 0 on refusal. */
    unsigned prepare_guards(const Vector&);
    /* Admit a session-local calendar on a proved invariant face. */
    unsigned prepare_composed_face();
    /* Admit a session-local calendar after refining a branching history. */
    unsigned prepare_history_four();
    /* Optional symbolic date recipe. 3 certifies all late exits; 1 tries each input. */
    unsigned prepare_late();
    /* Try only the prepared symbolic route. A declined entry has no result. */
    std::optional<Zero> try_late_date(const Vector&,mpz_srcptr horizon,std::size_t variable);
    std::size_t cache_bytes() const noexcept;
    std::size_t persistence_revision() const noexcept;
    Statistics statistics() const;
    std::size_t literal_work() const noexcept;
    std::size_t retained_bytes() const;
    /* Declarative, versioned recipe data.  import_state replays original PCs
       and verifies proofs rather than trusting serialized matrix identities. */
    using ReaderSelector = std::array<std::size_t,3>;
    std::string export_state() const;
    void import_state(const std::string&);
    std::string merge_state(const std::string& previous) const;
    /* A separate selector requests an older-readable body for SQLite. */
    std::string export_state(ReaderSelector* selector) const;
    std::string merge_state(const std::string& previous,ReaderSelector* selector) const;
    bool valid_reader(const ReaderSelector& selector) const;
};
} }
#endif
