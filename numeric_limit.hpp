#ifndef PID_NUMERIC_LIMIT_HPP
#define PID_NUMERIC_LIMIT_HPP

#include <cstddef>
#include <cstdint>
#include <gmp.h>
#include <stdexcept>

namespace d0::numeric_limit {

inline constexpr unsigned long console_bits = 1ul << 20;
inline constexpr std::size_t matrix_cells = std::size_t{1} << 20;
inline constexpr std::size_t matrix_bits = std::size_t{1} << 28;
inline thread_local unsigned long bits = 0;

class Scope {
    unsigned long previous;
public:
    explicit Scope(unsigned long limit) : previous(bits) { bits = limit; }
    ~Scope() { bits = previous; }
    Scope(const Scope&) = delete;
    Scope& operator=(const Scope&) = delete;
};

[[noreturn]] inline void exceeded() {
    throw std::runtime_error("La evaluacion supera el limite numerico de la consola.");
}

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
    if (bits && width && width > matrix_cells / width) exceeded();
}

template<class Values> inline void check_coefficients(const Values& values) {
    if (!bits) return;
    for (const auto& value : values) check_integer(value.v);
}

template<class Matrix> inline const Matrix& check_matrix(const Matrix& matrix,bool trusted_profile=false) {
    if (bits) {
        check_matrix_cells(matrix.n);
        if(trusted_profile&&matrix.profiled&&matrix.fits64){
            static_assert(matrix_cells<=matrix_bits/64);
            if(bits<64&&matrix.maximum>=(std::uint64_t{1}<<bits))exceeded();
            return matrix;
        }
        auto remaining = matrix_bits;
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
