#ifndef PID_FINITE_RETURNS_HPP
#define PID_FINITE_RETURNS_HPP
#include "d0.hpp"
#include "finite_returns_monomial.hpp"
#include "positive_fir.hpp"
#include <algorithm>
#include <array>
#include <functional>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <utility>

namespace pid_finite_returns {
using Rows=std::vector<pid_row>;
using Banks=std::vector<std::array<std::size_t,2>>;
using Gamma=std::vector<std::vector<d0::Vector>>;
struct EuclidMatrices {d0::Matrix repeat,swap,pre,background;};
/* The fields below are precisely the numeric Python ReturnSpec data. Unused
   fields stay empty; program identity belongs to the enclosing Word. */
struct Spec {
    unsigned kind=0;
    std::size_t width=0;
    std::vector<std::size_t> pcs;
    Banks banks;
    std::size_t horizon=0;
    Gamma gamma;
    std::size_t pc=0,p=0,q=0,orientation=0,warmup=0,polynomial=0,tail_h=0;
    d0::Z a,b;
    std::shared_ptr<const EuclidMatrices> euclid;
    std::vector<std::size_t> guards;
};
struct Kernel {
    std::shared_ptr<const d0::Matrix> matrix;
    const void* token=nullptr;
};
struct Ops {
    std::function<Kernel(d0::Matrix)> intern;
    std::function<d0::Vector(const Kernel&,const d0::Vector&,mpz_srcptr)> apply;
    std::function<bool(const Kernel&,mpz_srcptr,std::size_t,d0::Z&)> zero;
    std::function<std::shared_ptr<d0::SupportGraph>(const d0::Vector&)> support;
};
std::optional<Spec> recognize(std::size_t width,const Rows& rows);
class Plan;
}
#include "finite_returns_detail.hpp"
#include "finite_returns_recognize.hpp"
#include "finite_returns_plan.hpp"
#endif
