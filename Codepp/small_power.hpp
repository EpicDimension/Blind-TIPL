#ifndef PID_SMALL_POWER_HPP
#define PID_SMALL_POWER_HPP
#include "d0.hpp"
#include "fibonacci_power.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <array>
#include <stdexcept>

/* Cayley--Hamilton coefficients for 4..6 matrices. Basis containers hold
   borrowed pointers or shared_ptrs to A^0,...,A^(n-1); no Core dependency. */
namespace d0 { namespace small_power {
/* Each input column follows one weighted edge, a sink, or a short cycle.
   This needs no retained plan or square ladder, even for an enormous T. */
template<class Power> inline bool weighted_functional_power(const Matrix& a,mpz_srcptr exponent,Power power,Matrix& out){
    const auto n=a.n;if(n<2||n>16||a.a.size()!=n*n||mpz_sgn(exponent)<0)return false;
    const auto missing=static_cast<std::size_t>(-1);
    std::array<std::size_t,16> destinations;destinations.fill(missing);
    std::array<const Z*,16> weights{};
    for(std::size_t row=0;row<n;++row)for(std::size_t col=0;col<n;++col){const auto& value=a.a[row*n+col];
        if(mpz_sgn(value.v)<0)return false;if(mpz_sgn(value.v)){if(destinations[col]!=missing)return false;destinations[col]=row;weights[col]=&value;}}
    out=Matrix();out.n=n;out.a.resize(n*n);
    if(!mpz_sgn(exponent)){for(std::size_t i=0;i<n;++i)mpz_set_ui(out.a[i*n+i].v,1);return true;}
    struct Cached {Z gain,count,value;};std::vector<Cached> powers;powers.reserve(n);
    for(std::size_t source=0;source<n;++source){
        std::array<std::size_t,16> positions,path;positions.fill(missing);std::size_t length=0,current=source;
        while(current!=missing&&positions[current]==missing){positions[current]=length;path[length++]=current;current=destinations[current];}
        Z factor(1);std::size_t target;
        if(mpz_cmp_ui(exponent,static_cast<unsigned long>(length))<0){const auto steps=static_cast<std::size_t>(mpz_get_ui(exponent));target=path[steps];for(std::size_t i=0;i<steps;++i)numeric_limit::multiply(factor.v,factor.v,weights[path[i]]->v);}
        else if(current==missing)continue;
        else{
            const auto start=positions[current],period=length-start;Z count,gain(1);mpz_sub_ui(count.v,exponent,static_cast<unsigned long>(start));
            const auto phase=static_cast<std::size_t>(mpz_fdiv_q_ui(count.v,count.v,static_cast<unsigned long>(period)));
            for(std::size_t i=start;i<length;++i)numeric_limit::multiply(gain.v,gain.v,weights[path[i]]->v);
            Z base_count,difference;
            if(mpz_cmp_ui(exponent,static_cast<unsigned long>(n-period))>=0){mpz_sub_ui(base_count.v,exponent,static_cast<unsigned long>(n-period));mpz_fdiv_q_ui(base_count.v,base_count.v,static_cast<unsigned long>(period));}
            mpz_sub(difference.v,count.v,base_count.v);Z small=power(gain,difference.v);
            bool found=false;for(const auto& cached:powers)if(!mpz_cmp(cached.gain.v,gain.v)&&!mpz_cmp(cached.count.v,base_count.v)){factor=cached.value;found=true;break;}
            if(!found){factor=power(gain,base_count.v);powers.push_back({std::move(gain),std::move(base_count),factor});}
            for(std::size_t i=0;i<start+phase;++i)numeric_limit::multiply(small.v,small.v,weights[path[i]]->v);
            if(mpz_cmp_ui(small.v,1))numeric_limit::multiply(factor.v,factor.v,small.v);
            target=path[start+phase];
        }
        out.a[target*n+source]=std::move(factor);
    }return true;
}
namespace detail {
inline bool nonzero(const Z&value){return mpz_sgn(value.v)!=0;}
inline bool same(const Vector&a,const Vector&b){if(a.size()!=b.size())return false;for(std::size_t j=0;j<a.size();++j)if(mpz_cmp(a[j].v,b[j].v))return false;return true;}
inline unsigned long choose(unsigned long n,unsigned long k){if(k>n)return 0;if(k>n-k)k=n-k;unsigned long value=1;for(unsigned long j=1;j<=k;++j)value=value*(n-k+j)/j;return value;}
inline void width(std::size_t n){if(n<1||n>16)throw std::invalid_argument("small-power degree must be 1..16");}
inline Vector unit(std::size_t n,std::size_t at){Vector out(n);mpz_set_ui(out[at].v,1);return out;}
inline void reduce(Vector&values,const Vector&modulus){const auto n=modulus.size();for(std::size_t degree=values.size();degree>n;){--degree;if(nonzero(values[degree]))for(std::size_t j=0;j<n;++j)if(nonzero(modulus[j]))mpz_addmul(values[degree-n+j].v,values[degree].v,modulus[j].v);}values.resize(n);}
template<class Basis> inline void shape(const Matrix&a,const Basis&basis){if(a.n<4||a.n>16||a.a.size()!=a.n*a.n||basis.size()!=a.n)throw std::invalid_argument("small-power basis width differs");for(const auto&matrix:basis)if(!matrix||matrix->n!=a.n||matrix->a.size()!=a.n*a.n)throw std::invalid_argument("small-power basis dimensions differ");}
inline Z integer_power(const Z&base,mpz_srcptr count){
    Z out;
    if(!mpz_sgn(count)){mpz_set_ui(out.v,1);return out;}
    if(!mpz_sgn(base.v)||mpz_cmp_ui(base.v,1)==0)return base;
    numeric_limit::check_power(base.v,count);
    if(mpz_fits_ulong_p(count)){
        mpz_pow_ui(out.v,base.v,mpz_get_ui(count));
        numeric_limit::check_integer(out.v);
        return out;
    }
    mpz_set_ui(out.v,1);
    Z square(base);
    const auto bits=mpz_sizeinbase(count,2);
    for(std::size_t i=0;i<bits;++i){
        if(mpz_tstbit(count,static_cast<mp_bitcnt_t>(i)))mpz_mul(out.v,out.v,square.v);
        if(i+1<bits)mpz_mul(square.v,square.v,square.v);
    }
    return out;
}
}

inline Vector multiply_mod(const Vector&left,const Vector&right,const Vector&modulus){
    const auto n=modulus.size();detail::width(n);if(left.size()!=n||right.size()!=n)throw std::invalid_argument("small-power coefficient width differs");Vector out(2*n-1);
    for(std::size_t i=0;i<n;++i)if(detail::nonzero(left[i]))for(std::size_t j=0;j<n;++j)if(detail::nonzero(right[j]))mpz_addmul(out[i+j].v,left[i].v,right[j].v);
    detail::reduce(out,modulus);return out;
}
inline Vector square_mod(const Vector&value,const Vector&modulus){
    const auto n=modulus.size();detail::width(n);if(value.size()!=n)throw std::invalid_argument("small-power coefficient width differs");Vector out(2*n-1);Z term;
    for(std::size_t i=0;i<n;++i)if(detail::nonzero(value[i])){mpz_addmul(out[2*i].v,value[i].v,value[i].v);for(std::size_t j=i+1;j<n;++j)if(detail::nonzero(value[j])){mpz_mul(term.v,value[i].v,value[j].v);mpz_mul_2exp(term.v,term.v,1);mpz_add(out[i+j].v,out[i+j].v,term.v);}}
    detail::reduce(out,modulus);return out;
}

template<class Basis> inline Vector modulus(const Matrix&a,const Basis&basis){
    detail::shape(a,basis);const auto n=a.n;Vector traces(n),characteristic(n+1),out(n);mpz_set_ui(characteristic[0].v,1);
    for(std::size_t power=1;power<n;++power)for(std::size_t i=0;i<n;++i)mpz_add(traces[power-1].v,traces[power-1].v,basis[power]->a[i*n+i].v);
    for(std::size_t i=0;i<n;++i)for(std::size_t k=0;k<n;++k)if(detail::nonzero(a.a[i*n+k])&&detail::nonzero(basis[n-1]->a[k*n+i]))mpz_addmul(traces[n-1].v,a.a[i*n+k].v,basis[n-1]->a[k*n+i].v);
    for(std::size_t k=1;k<=n;++k){Z value;for(std::size_t i=1;i<=k;++i)mpz_submul(value.v,characteristic[k-i].v,traces[i-1].v);if(!mpz_divisible_ui_p(value.v,static_cast<unsigned long>(k)))throw std::invalid_argument("small-power trace identity is not integral");mpz_divexact_ui(characteristic[k].v,value.v,static_cast<unsigned long>(k));}
    for(std::size_t i=0;i<n;++i)mpz_neg(out[i].v,characteristic[n-i].v);return out;
}

inline Vector coefficients(const Vector&modulus,std::vector<Vector>&ladder,mpz_srcptr exponent){
    if(mpz_sgn(exponent)<0)throw std::invalid_argument("negative small-power exponent");const auto n=modulus.size();detail::width(n);if(n==1){Vector out;out.push_back(detail::integer_power(modulus[0],exponent));return out;}if(ladder.empty())ladder.push_back(detail::unit(n,1));
    if(mpz_cmp_ui(exponent,static_cast<unsigned long>(n))<0)return detail::unit(n,static_cast<std::size_t>(mpz_get_ui(exponent)));
    if(n<=3){Z root,divisor,expected;bool fibonacci=n==2&&mpz_cmp_ui(modulus[0].v,1)==0&&mpz_cmp_ui(modulus[1].v,1)==0;
        if(n==3){mpz_sub_ui(root.v,modulus[2].v,1);mpz_neg(expected.v,root.v);if(!mpz_cmp(expected.v,modulus[0].v)){mpz_ui_sub(expected.v,1,root.v);fibonacci=!mpz_cmp(expected.v,modulus[1].v);}if(fibonacci)fibonacci_power::denominator(divisor,root);}
        if(fibonacci){Vector out;const auto bits=mpz_sizeinbase(exponent,2);for(std::size_t bit=0;bit<bits;++bit){if(bit==ladder.size()){
                if(n==2){auto pair=fibonacci_power::square(ladder.back()[0],ladder.back()[1],bit==1);Vector next;next.push_back(std::move(pair.first));next.push_back(std::move(pair.second));ladder.push_back(std::move(next));}
                else{auto triple=fibonacci_power::square(ladder.back(),root,divisor,bit==1);Vector next;for(auto& value:triple)next.push_back(std::move(value));ladder.push_back(std::move(next));}}
            if(mpz_tstbit(exponent,static_cast<mp_bitcnt_t>(bit))){if(out.empty())out=ladder[bit];else if(n==2){auto pair=fibonacci_power::product(out[0],out[1],ladder[bit][0],ladder[bit][1]);out[0]=std::move(pair.first);out[1]=std::move(pair.second);}else{auto triple=fibonacci_power::product(out,ladder[bit],root,divisor);for(std::size_t i=0;i<3;++i)out[i]=std::move(triple[i]);}}}return out;}
    }
    if(n==2&&!detail::nonzero(modulus[0])&&mpz_sgn(modulus[1].v)>=0){Z count;mpz_sub_ui(count.v,exponent,1);Vector out(2);out[1]=detail::integer_power(modulus[1],count.v);return out;}
    if(n==3&&!detail::nonzero(modulus[0])&&mpz_sgn(modulus[1].v)<=0){Z gain,expected;mpz_neg(gain.v,modulus[1].v);mpz_add_ui(expected.v,gain.v,1);if(!mpz_cmp(expected.v,modulus[2].v)){Z count,sum;mpz_sub_ui(count.v,exponent,1);if(mpz_cmp_ui(gain.v,1)==0)sum=count;else{sum=detail::integer_power(gain,count.v);mpz_sub_ui(sum.v,sum.v,1);mpz_sub_ui(expected.v,gain.v,1);mpz_divexact(sum.v,sum.v,expected.v);}Vector out(3);out[2]=sum;mpz_ui_sub(out[1].v,1,sum.v);return out;}}
    std::size_t nonzero=0,position=0;bool one=false,unipotent=true;
    for(std::size_t i=0;i<n;++i){if(detail::nonzero(modulus[i])){++nonzero;position=i;one=mpz_cmp_ui(modulus[i].v,1)==0;}auto value=static_cast<long>(detail::choose(static_cast<unsigned long>(n),static_cast<unsigned long>(i)));if((n-i)%2==0)value=-value;if(mpz_cmp_si(modulus[i].v,value))unipotent=false;}
    if(!nonzero)return mpz_cmp_ui(exponent,static_cast<unsigned long>(n))>=0?Vector(n):detail::unit(n,static_cast<std::size_t>(mpz_get_ui(exponent)));
    if(nonzero==1&&one){if(mpz_cmp_ui(exponent,static_cast<unsigned long>(n))<0)return detail::unit(n,static_cast<std::size_t>(mpz_get_ui(exponent)));const auto period=static_cast<unsigned long>(n-position);const auto phase=(mpz_fdiv_ui(exponent,period)+period-static_cast<unsigned long>(position)%period)%period;return detail::unit(n,position+phase);}
    if(unipotent&&!numeric_limit::bits){Vector out(n);Z value;for(std::size_t j=0;j<n;++j){mpz_bin_ui(value.v,exponent,static_cast<unsigned long>(j));for(std::size_t i=0;i<=j;++i){const auto scale=detail::choose(static_cast<unsigned long>(j),static_cast<unsigned long>(i));if((j-i)%2)mpz_submul_ui(out[i].v,value.v,scale);else mpz_addmul_ui(out[i].v,value.v,scale);}}return out;}
    if(unipotent){
        Vector out(n);Z count,left,right;
        for(std::size_t i=0;i<n;++i){
            numeric_limit::binomial(left.v,exponent,static_cast<unsigned long>(i));
            mpz_sub_ui(count.v,exponent,static_cast<unsigned long>(i+1));
            numeric_limit::binomial(right.v,count.v,static_cast<unsigned long>(n-1-i));
            numeric_limit::multiply(out[i].v,left.v,right.v);
            if((n-1-i)%2)mpz_neg(out[i].v,out[i].v);
        }
        return out;
    }
    if(mpz_sgn(modulus.back().v)>0&&mpz_divisible_ui_p(modulus.back().v,static_cast<unsigned long>(n))){
        Z root;mpz_divexact_ui(root.v,modulus.back().v,static_cast<unsigned long>(n));bool repeated=true;Z root_power(1),expected;
        for(std::size_t degree=1;degree<=n;++degree){mpz_mul(root_power.v,root_power.v,root.v);mpz_mul_ui(expected.v,root_power.v,detail::choose(static_cast<unsigned long>(n),static_cast<unsigned long>(degree)));if(degree%2==0)mpz_neg(expected.v,expected.v);if(mpz_cmp(expected.v,modulus[n-degree].v)){repeated=false;break;}}
        if(repeated&&mpz_sizeinbase(exponent,2)<=64){
            Vector out(n);Z count,a,b;
            mpz_sub_ui(count.v,exponent,static_cast<unsigned long>(n-1));
            Z power=detail::integer_power(root,count.v);
            for(std::size_t end=n;end;){
                const auto i=--end;
                numeric_limit::binomial(a.v,exponent,static_cast<unsigned long>(i));
                mpz_sub_ui(count.v,exponent,static_cast<unsigned long>(i+1));
                numeric_limit::binomial(b.v,count.v,static_cast<unsigned long>(n-1-i));
                numeric_limit::multiply(out[i].v,a.v,b.v);
                numeric_limit::multiply(out[i].v,out[i].v,power.v);
                if((n-1-i)%2)mpz_neg(out[i].v,out[i].v);
                if(i)numeric_limit::multiply(power.v,power.v,root.v);
            }
            return out;
        }
    }
    Vector out;Z remaining;mpz_set(remaining.v,exponent);std::size_t bit=0;
    while(mpz_sgn(remaining.v)){
        if(bit==ladder.size()){
            numeric_limit::check_coefficients(ladder.back());
            auto square=square_mod(ladder.back(),modulus);
            numeric_limit::check_coefficients(square);
            ladder.push_back(std::move(square));
        }
        if(mpz_odd_p(remaining.v)){
            numeric_limit::check_coefficients(ladder[bit]);
            out=out.empty()?ladder[bit]:multiply_mod(out,ladder[bit],modulus);
            numeric_limit::check_coefficients(out);
        }
        mpz_fdiv_q_2exp(remaining.v,remaining.v,1);
        ++bit;
    }
    return out;
}

template<class Basis> inline Matrix materialize(const Vector&coefficients,const Basis&basis){
    const auto degree=coefficients.size();detail::width(degree);if(basis.size()!=degree||!basis[0])throw std::invalid_argument("small-power basis width differs");const auto n=basis[0]->n;numeric_limit::check_matrix_cells(n);numeric_limit::check_coefficients(coefficients);Matrix out;out.n=n;out.a.resize(n*n);
    for(std::size_t k=0;k<degree;++k){if(!basis[k]||basis[k]->n!=n||basis[k]->a.size()!=n*n)throw std::invalid_argument("small-power basis dimensions differ");if(!detail::nonzero(coefficients[k]))continue;
        const auto unit=mpz_cmpabs_ui(coefficients[k].v,1)==0?mpz_sgn(coefficients[k].v):0;for(std::size_t i=0;i<n*n;++i)if(detail::nonzero(basis[k]->a[i])){if(unit>0)mpz_add(out.a[i].v,out.a[i].v,basis[k]->a[i].v);else if(unit<0)mpz_sub(out.a[i].v,out.a[i].v,basis[k]->a[i].v);else numeric_limit::add_product(out.a[i].v,coefficients[k].v,basis[k]->a[i].v);}}
    numeric_limit::check_matrix(out);
    return out;
}

/* Saturate a positive entry only after proving it cannot fit the final power.
   A later zero coefficient can still erase it. Negative cells exist in this
   scratch computation only and are never published as matrix powers. */
inline Matrix bounded_power(const Matrix& a,mpz_srcptr exponent){
    const auto n=a.n;
    detail::width(n);
    if(a.a.size()!=n*n||mpz_sgn(exponent)<0||!numeric_limit::bits)
        throw std::invalid_argument("invalid bounded small power");
    numeric_limit::check_matrix_cells(n);
    auto blank=[&]{Matrix out;out.n=n;out.a.resize(n*n);return out;};
    if(!mpz_sgn(exponent)){
        auto out=blank();
        for(std::size_t i=0;i<n;++i)mpz_set_ui(out.a[i*n+i].v,1);
        return out;
    }
    const auto limit=std::min<std::size_t>(numeric_limit::bits,numeric_limit::aggregate_bits-n*n+1);
    std::array<std::uint32_t,16> outgoing{};
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)
        if(detail::nonzero(a.a[i*n+j]))outgoing[j]|=std::uint32_t{1}<<i;
    auto live=(std::uint32_t{1}<<n)-1;
    for(;;){
        std::uint32_t following=0;
        for(std::size_t i=0;i<n;++i)if(outgoing[i]&live)following|=std::uint32_t{1}<<i;
        if(following==live)break;
        live=following;
    }
    const auto overflow=[&](Z& cell,std::size_t row){
        // From here a positive path of every length exists.
        if(live&(std::uint32_t{1}<<row))numeric_limit::exceeded();
        Z marker;mpz_set_si(marker.v,-1);cell=std::move(marker);
    };
    const auto product=[&](const Matrix& left,const Matrix& right){
        auto out=blank();
        for(std::size_t i=0;i<n;++i)for(std::size_t k=0;k<n;++k){
            const auto& x=left.a[i*n+k];const auto sx=mpz_sgn(x.v);
            if(!sx)continue;
            for(std::size_t j=0;j<n;++j){
                const auto& y=right.a[k*n+j];const auto sy=mpz_sgn(y.v);
                auto& sum=out.a[i*n+j];
                if(!sy||mpz_sgn(sum.v)<0)continue;
                if(sx<0||sy<0||mpz_sizeinbase(x.v,2)>limit-(mpz_sizeinbase(y.v,2)-1))
                    overflow(sum,i);
                else{
                    mpz_addmul(sum.v,x.v,y.v);
                    if(mpz_sizeinbase(sum.v,2)>limit)overflow(sum,i);
                }
            }
        }
        return out;
    };
    Matrix result,square=blank();
    for(std::size_t i=0;i<n*n;++i){
        if(mpz_sizeinbase(a.a[i].v,2)>limit)overflow(square.a[i],i/n);
        else square.a[i]=a.a[i];
    }
    const auto bits=mpz_sizeinbase(exponent,2);
    for(std::size_t bit=0;bit<bits;++bit){
        if(mpz_tstbit(exponent,static_cast<mp_bitcnt_t>(bit)))
            result=result.n?product(result,square):square;
        if(bit+1==bits)break;
        auto following=product(square,square);
        if(detail::same(following.a,square.a)){
            result=result.n?product(result,square):std::move(square);
            break;
        }
        square=std::move(following);
    }
    for(const auto& cell:result.a)if(mpz_sgn(cell.v)<0)numeric_limit::exceeded();
    numeric_limit::check_matrix(result);
    return result;
}
template<class Basis> inline bool validate_basis(const Matrix&a,const Vector&reduction,const Basis&basis){
    try{detail::shape(a,basis);const auto n=a.n;if(reduction.size()!=n)return false;
        for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)if(mpz_cmp_ui(basis[0]->a[i*n+j].v,i==j?1:0))return false;
        for(std::size_t power=1;power<n;++power)for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){Z value;for(std::size_t k=0;k<n;++k)mpz_addmul(value.v,a.a[i*n+k].v,basis[power-1]->a[k*n+j].v);if(mpz_cmp(value.v,basis[power]->a[i*n+j].v))return false;}
        if(!detail::same(modulus(a,basis),reduction))return false;
        for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){Z actual,expected;for(std::size_t k=0;k<n;++k){mpz_addmul(actual.v,a.a[i*n+k].v,basis[n-1]->a[k*n+j].v);mpz_addmul(expected.v,reduction[k].v,basis[k]->a[i*n+j].v);}if(mpz_cmp(actual.v,expected.v))return false;}return true;
    }catch(const std::invalid_argument&){return false;}
}
inline bool validate_ladder(const Vector&modulus,const std::vector<Vector>&ladder){
    if(modulus.empty()||modulus.size()>16)return false;if(modulus.size()==1)return ladder.empty();if(ladder.empty()||!detail::same(ladder[0],detail::unit(modulus.size(),1)))return false;
    for(const auto&row:ladder)if(row.size()!=modulus.size())return false;for(std::size_t i=1;i<ladder.size();++i)if(!detail::same(square_mod(ladder[i-1],modulus),ladder[i]))return false;return true;
}
} }
#endif
