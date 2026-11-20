#ifndef PID_NUMERIC_LIMIT_HPP
#define PID_NUMERIC_LIMIT_HPP

#include <cstddef>
#include <cstdint>
#include <gmp.h>
#include <limits>
#include <stdexcept>

namespace d0::numeric_limit {

inline constexpr std::uint64_t console_bits = std::uint64_t{1} << 20;
inline constexpr std::size_t matrix_cells = std::size_t{1} << 20;
inline constexpr std::size_t matrix_bits = std::size_t{1} << 28;
inline thread_local std::uint64_t bits = 0;
inline thread_local std::size_t aggregate_bits = matrix_bits;

class Scope {
    std::uint64_t previous;
    std::size_t previous_aggregate;
public:
    explicit Scope(std::uint64_t limit, std::size_t aggregate = 0)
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

// Read a natural number without truncation on LLP64 or on a 32-bit GMP.
inline bool try_uint64(mpz_srcptr value, std::uint64_t& result) {
    if (mpz_sgn(value) < 0) return false;
    if constexpr (GMP_NUMB_BITS == 64) {
        if (mpz_size(value) > 1) return false;
        result = mpz_getlimbn(value, 0);
    } else if constexpr (GMP_NUMB_BITS == 32) {
        if (mpz_size(value) > 2) return false;
        result = mpz_getlimbn(value, 0) | (std::uint64_t(mpz_getlimbn(value, 1)) << 32);
    } else {
        if (mpz_sizeinbase(value, 2) > 64) return false;
        result = 0;
        mpz_export(&result, nullptr, -1, sizeof(result), 0, 0, value);
    }
    return true;
}

// For |base| >= 2, the power has at least 1 + exponent * floor(log2(|base|)) bits.
inline void check_power(mpz_srcptr base, mpz_srcptr exponent) {
    if (!bits || mpz_cmpabs_ui(base, 1) <= 0) return;
    const auto maximum = (bits - 1) / (mpz_sizeinbase(base, 2) - 1);
    if (maximum <= std::numeric_limits<unsigned long>::max()) {
        if (mpz_cmp_ui(exponent, static_cast<unsigned long>(maximum)) > 0) exceeded();
    } else if (mpz_sgn(exponent) > 0) {
        std::uint64_t value;
        if (!try_uint64(exponent, value) || value > maximum) exceeded();
    }
}

inline void check_power(mpz_srcptr base, std::uint64_t exponent) {
    if (!bits || mpz_cmpabs_ui(base, 1) <= 0) return;
    if (exponent > (bits - 1) / (mpz_sizeinbase(base, 2) - 1)) exceeded();
}

inline void check_integer(mpz_srcptr value) {
    if (bits && mpz_sizeinbase(value, 2) > bits) exceeded();
}

// Prove overflow conservatively, without materializing the coefficient.
inline bool binomial_exceeds(mpz_srcptr n, unsigned long k, std::uint64_t limit) {
    const bool negative = mpz_sgn(n) < 0;
    if (!negative && mpz_cmp_ui(n, k) < 0) return false;
    if (!limit) return true;

    auto degree = k;
    bool reduced = negative;
    if (negative) {
        // |C(-a,k)| = C(a+k-1,k). Compare a-1 to k without making a+k-1.
        if (mpz_cmpabs_ui(n, k) <= 0) degree = mpz_get_ui(n) - 1;
    } else {
        std::uint64_t top;
        reduced = try_uint64(n, top);
        if (reduced) {
            const auto other = top - degree;
            if (other < degree) degree = static_cast<unsigned long>(other);
        }
    }
    if (!degree) return false;

    // Each factor (top-i)/(degree-i) is at least top/degree.
    std::size_t denominator_bits = 0;
    for (auto value = degree - 1; value; value >>= 1) ++denominator_bits;
    const auto numerator_bits = mpz_sizeinbase(n, 2) - 1;
    if (numerator_bits > denominator_bits &&
        degree > (limit - 1) / (numerator_bits - denominator_bits)) return true;

    if (!reduced) return false;
    // top >= 2*degree. The central coefficient is the largest of a
    // row whose sum is 2^(2*degree), so C(top,degree) is at least
    // 2^(2*degree) / (2*degree+1), and it is also at least 2^degree.
    // Compare the exponent without forming 2*degree or overflowing.
    if (degree > limit - 1) return true;
    const auto loss = denominator_bits + 2;
    return degree > loss && degree - loss > limit - 1 - degree;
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
