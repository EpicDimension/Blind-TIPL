#ifndef PID_NUMERIC_LIMIT_HPP
#define PID_NUMERIC_LIMIT_HPP

#include <cstddef>
#include <cstdint>
#include <gmp.h>
#include <limits>
#include <stdexcept>

namespace d0::numeric_limit {

inline constexpr unsigned long console_bits = 1ul << 20;
inline constexpr std::size_t matrix_cells = std::size_t{1} << 20;
inline constexpr std::size_t matrix_bits = std::size_t{1} << 28;
inline thread_local unsigned long bits = 0;
inline thread_local std::size_t aggregate_bits = matrix_bits;

class Scope {
    unsigned long previous;
    std::size_t previous_aggregate;
public:
    explicit Scope(unsigned long limit, std::size_t aggregate = 0)
        : previous(bits), previous_aggregate(aggregate_bits) {
        bits = limit;
        if (aggregate) aggregate_bits = aggregate;
    }
    ~Scope() { bits = previous; aggregate_bits = previous_aggregate; }
    Scope(const Scope&) = delete;
    Scope& operator=(const Scope&) = delete;
};

class Exceeded : public std::runtime_error {
public:
    Exceeded() : std::runtime_error("La evaluacion supera el limite numerico de la consola.") {}
};

[[noreturn]] inline void exceeded() { throw Exceeded(); }

// For |base| >= 2, the power has at least 1 + exponent * floor(log2(|base|)) bits.
inline void check_power(mpz_srcptr base, mpz_srcptr exponent) {
    if (!bits || mpz_cmpabs_ui(base, 1) <= 0) return;
    const auto maximum = static_cast<unsigned long>((bits - 1) / (mpz_sizeinbase(base, 2) - 1));
    if (mpz_cmp_ui(exponent, maximum) > 0) exceeded();
}

inline void check_power(mpz_srcptr base, unsigned long exponent) {
    if (!bits || mpz_cmpabs_ui(base, 1) <= 0) return;
    if (exponent > (bits - 1) / (mpz_sizeinbase(base, 2) - 1)) exceeded();
}

inline void check_integer(mpz_srcptr value) {
    if (bits && mpz_sizeinbase(value, 2) > bits) exceeded();
}

// Each factor (n-i)/(k-i) is at least n/k. Using ceil(log2(k))
// gives a conservative integer bound without allocating a quotient.
inline bool binomial_exceeds(mpz_srcptr n, unsigned long k, std::size_t limit) {
    if (!limit) return mpz_sgn(n)>=0 && mpz_cmp_ui(n,k)>=0;
    if (k && mpz_sgn(n) > 0 && mpz_cmp_ui(n, k) > 0) {
        auto degree = k;
        if (mpz_fits_ulong_p(n)) {
            const auto other = mpz_get_ui(n) - degree;
            if (other < degree) degree = other;
        }
        std::size_t denominator_bits = 0;
        for (auto value = degree - 1; value; value >>= 1) ++denominator_bits;
        const auto numerator_bits = mpz_sizeinbase(n, 2) - 1;
        return numerator_bits > denominator_bits &&
            degree > (limit - 1) / (numerator_bits - denominator_bits);
    }
    return false;
}

inline void binomial(mpz_ptr out, mpz_srcptr n, unsigned long k) {
    if (bits && binomial_exceeds(n,k,bits)) exceeded();
    mpz_bin_ui(out, n, k);
    check_integer(out);
}

// The magnitude of a nonzero product needs at least a_bits + b_bits - 1 bits.
inline void check_product(mpz_srcptr a, mpz_srcptr b) {
    if (!bits || !mpz_sgn(a) || !mpz_sgn(b)) return;
    const auto a_bits = mpz_sizeinbase(a, 2);
    if (a_bits > bits || mpz_sizeinbase(b, 2) - 1 > bits - a_bits) exceeded();
}

inline void multiply(mpz_ptr out, mpz_srcptr a, mpz_srcptr b) {
    check_product(a, b);
    mpz_mul(out, a, b);
    check_integer(out);
}

inline void add(mpz_ptr out, mpz_srcptr a, mpz_srcptr b) {
    mpz_add(out, a, b);
    check_integer(out);
}

inline void add_product(mpz_ptr out, mpz_srcptr a, mpz_srcptr b) {
    check_product(a, b);
    mpz_addmul(out, a, b);
    check_integer(out);
}

inline void subtract_product(mpz_ptr out, mpz_srcptr a, mpz_srcptr b) {
    check_product(a, b);
    mpz_submul(out, a, b);
    check_integer(out);
}

inline void check_matrix_cells(std::size_t width) {
    if (bits && width && (width > matrix_cells / width || width > aggregate_bits / width)) exceeded();
}

template<class Values> inline void check_coefficients(const Values& values) {
    if (!bits) return;
    for (const auto& value : values) check_integer(value.v);
}

template<class Values> inline const Values& check_state(const Values& values) {
    if (bits) {
        auto remaining = aggregate_bits;
        for (const auto& value : values) {
            const auto used = mpz_sizeinbase(value.v, 2);
            if (used > bits || used > remaining) exceeded();
            remaining -= used;
        }
    }
    return values;
}

template<class Matrix> inline void profile_matrix(const Matrix& matrix) {
    std::size_t maximum = 0, total = 0;
    for (const auto& value : matrix.a) {
        const auto used = mpz_sizeinbase(value.v, 2);
        if (used > maximum) maximum = used;
        const auto room = std::numeric_limits<std::size_t>::max() - total;
        total += used < room ? used : room;
    }
    matrix.max_bits = maximum;
    matrix.total_bits = total;
}

template<class Matrix> inline const Matrix& check_matrix(const Matrix& matrix,bool trusted_profile=false,
                                                        std::size_t padding=0) {
    if (bits) {
        check_matrix_cells(matrix.n);
        if (padding > aggregate_bits) exceeded();
        auto remaining = aggregate_bits - padding;
        if (trusted_profile && matrix.total_bits) {
            if (matrix.max_bits > bits || matrix.total_bits > remaining) exceeded();
            return matrix;
        }
        if(trusted_profile&&matrix.profiled&&matrix.fits64&&matrix.a.size()<=remaining/64){
            if(bits<64&&matrix.maximum>=(std::uint64_t{1}<<bits))exceeded();
            return matrix;
        }
        for (const auto& value : matrix.a) {
            const auto used = mpz_sizeinbase(value.v, 2);
            if (used > bits || used > remaining) exceeded();
            remaining -= used;
        }
    }
    return matrix;
}

}
#endif
