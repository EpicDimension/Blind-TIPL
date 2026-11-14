#ifndef PID_NUMERIC_LIMIT_HPP
#define PID_NUMERIC_LIMIT_HPP

#include <gmp.h>
#include <stdexcept>

namespace d0::numeric_limit {

inline constexpr unsigned long console_bits = 1ul << 20;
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

inline void check_integer(mpz_srcptr value) {
    if (bits && mpz_sizeinbase(value, 2) > bits) exceeded();
}

template<class Values> inline void check_coefficients(const Values& values) {
    if (!bits) return;
    for (const auto& value : values) check_integer(value.v);
}

}
#endif
