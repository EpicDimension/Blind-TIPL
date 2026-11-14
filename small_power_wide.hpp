#ifndef PID_SMALL_POWER_WIDE_HPP
#define PID_SMALL_POWER_WIDE_HPP
#include "small_power.hpp"
#include <algorithm>
#include <utility>

/* Deterministic, exact annihilators. Only the final positive basis and scalar
   ladder survive cooking; capped searches retain no negative metadata. */
namespace d0 { namespace small_power {
namespace wide_detail {
constexpr std::size_t bit_cap=16384;
inline std::size_t bits(const Z&x){return mpz_sgn(x.v)?static_cast<std::size_t>(mpz_sizeinbase(x.v,2)):0;}
inline std::size_t maximum_bits(const Vector&v){std::size_t out=0;for(const auto&x:v)out=std::max(out,bits(x));return out;}
struct Echelon {
    std::vector<std::pair<std::size_t,Vector>> rows;
    bool add(Vector row,std::size_t cap){
        if(maximum_bits(row)>bit_cap)return false;
        for(const auto& previous:rows){const auto pivot=previous.first;const auto&base=previous.second;if(!mpz_sgn(row[pivot].v))continue;
            const Z a=base[pivot],b=row[pivot];if(std::max(bits(a),bits(b))+std::max(maximum_bits(row),maximum_bits(base))>bit_cap)return false;
            Z divisor;for(std::size_t j=0;j<row.size();++j){mpz_mul(row[j].v,row[j].v,a.v);mpz_submul(row[j].v,b.v,base[j].v);mpz_gcd(divisor.v,divisor.v,row[j].v);}
            if(mpz_cmp_ui(divisor.v,1)>0)for(auto&value:row)mpz_divexact(value.v,value.v,divisor.v);
        }
        std::size_t pivot=0;while(pivot<row.size()&&!mpz_sgn(row[pivot].v))++pivot;
        if(pivot==row.size())return true;if(rows.size()==cap)return false;
        if(mpz_sgn(row[pivot].v)<0)for(auto&value:row)mpz_neg(value.v,value.v);
        auto at=std::lower_bound(rows.begin(),rows.end(),pivot,[](const auto&r,std::size_t p){return r.first<p;});rows.insert(at,{pivot,std::move(row)});return true;
    }
};
inline std::size_t rank(const Matrix&a,unsigned shift){
    Echelon echelon;for(std::size_t i=0;i<a.n;++i){Vector row;row.reserve(a.n);for(std::size_t j=0;j<a.n;++j){row.push_back(a.a[i*a.n+j]);if(i==j&&shift)mpz_sub_ui(row.back().v,row.back().v,shift);}if(!echelon.add(std::move(row),3))return static_cast<std::size_t>(-1);}return echelon.rows.size();
}
template<class Basis> inline bool annihilates(const Vector&poly,const Basis&basis){
    if(poly.size()>basis.size())return false;const auto n=basis[0]->n;
    auto check=[&](std::size_t at){Z value;for(std::size_t j=0;j<poly.size();++j)if(mpz_sgn(poly[j].v))mpz_addmul(value.v,poly[j].v,basis[j]->a[at].v);return !mpz_sgn(value.v);};
    for(std::size_t i=0;i<n;++i)if(!check(i*n+i))return false;
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)if(i!=j&&!check(i*n+j))return false;return true;
}
inline bool candidate(const Echelon&echelon,Vector&polynomial){
    const auto degree=echelon.rows.size();if(!degree)return false;polynomial=Vector(degree+1);mpz_set_ui(polynomial[degree].v,1);
    for(std::size_t end=degree;end;){const auto index=--end;const auto&item=echelon.rows[index];if(item.first!=index)return false;Z value;std::size_t terms=0,product_bits=0;for(std::size_t j=index+1;j<=degree;++j)if(mpz_sgn(item.second[j].v)&&mpz_sgn(polynomial[j].v)){++terms;product_bits=std::max(product_bits,bits(item.second[j])+bits(polynomial[j]));}
        std::size_t count_bits=0;for(auto count=terms?terms-1:0;count;count>>=1)++count_bits;if(product_bits+count_bits>bit_cap)return false;
        for(std::size_t j=index+1;j<=degree;++j)mpz_submul(value.v,item.second[j].v,polynomial[j].v);if(!mpz_divisible_p(value.v,item.second[index].v))return false;mpz_divexact(polynomial[index].v,value.v,item.second[index].v);
    }return true;
}
inline Vector reduction(const Vector&poly){Vector out(poly.size()-1);for(std::size_t j=0;j<out.size();++j)mpz_neg(out[j].v,poly[j].v);return out;}
}

inline std::size_t scalar_dag_degree(const Matrix&a,Z&root){
    if(!a.n)return 0;root=a.a[0];for(std::size_t i=1;i<a.n;++i)if(mpz_cmp(root.v,a.a[i*a.n+i].v))return 0;
    std::vector<std::size_t> indegree(a.n),height(a.n,1),queue;queue.reserve(a.n);
    for(std::size_t j=0;j<a.n;++j)for(std::size_t i=0;i<a.n;++i)if(i!=j&&mpz_sgn(a.a[i*a.n+j].v))++indegree[i];
    for(std::size_t i=0;i<a.n;++i)if(!indegree[i])queue.push_back(i);
    for(std::size_t at=0;at<queue.size();++at){const auto j=queue[at];for(std::size_t i=0;i<a.n;++i)if(i!=j&&mpz_sgn(a.a[i*a.n+j].v)){height[i]=std::max(height[i],height[j]+1);if(!--indegree[i])queue.push_back(i);}}
    return queue.size()==a.n?*std::max_element(height.begin(),height.end()):0;
}
inline bool selected_wide(const Matrix&a,mpz_srcptr count){
    if(a.n<7||a.n>16)return false;const auto maximum=wide_detail::maximum_bits(a.a);
    if(mpz_cmp_ui(count,maximum<=8?4096ul:1024ul)<0)return false;
    if(a.n>=9&&mpz_cmp_ui(count,16384)<0){Z root;if(scalar_dag_degree(a,root)&&mpz_cmp_ui(root.v,1)<=0)return false;}return true;
}
template<class Basis> inline bool geometric_power(const Vector&reduction,const Basis&basis,mpz_srcptr count,Matrix&out){
    const auto degree=reduction.size();if(!mpz_sgn(count)||basis.size()!=degree||degree<2||degree>3||mpz_sgn(reduction[0].v))return false;
    Z factor,remaining;mpz_sub_ui(remaining.v,count,1);
    if(degree==2){if(mpz_sgn(reduction[1].v)<0)return false;factor=detail::integer_power(reduction[1],remaining.v);}
    else{if(mpz_sgn(reduction[1].v)>0)return false;Z gain,divisor;mpz_neg(gain.v,reduction[1].v);mpz_add_ui(divisor.v,gain.v,1);if(mpz_cmp(divisor.v,reduction[2].v))return false;if(mpz_cmp_ui(gain.v,1)==0)factor=remaining;else{factor=detail::integer_power(gain,remaining.v);mpz_sub_ui(factor.v,factor.v,1);mpz_sub_ui(divisor.v,gain.v,1);mpz_divexact(factor.v,factor.v,divisor.v);}}
    const auto n=basis[0]->n;out=Matrix();out.n=n;out.a.resize(n*n);
    if(degree==2){for(std::size_t at=0;at<n*n;++at)mpz_mul(out.a[at].v,basis[1]->a[at].v,factor.v);}
    else for(std::size_t at=0;at<n*n;++at){mpz_sub(out.a[at].v,basis[2]->a[at].v,basis[1]->a[at].v);mpz_mul(out.a[at].v,out.a[at].v,factor.v);mpz_add(out.a[at].v,out.a[at].v,basis[1]->a[at].v);}return true;
}

/* extend(k) appends the existing shared positive powers through A^(k-1). */
template<class Basis,class Extend> inline Vector prepare_wide(const Matrix&a,Basis&basis,Extend extend){
    if(a.n<7||a.n>16)throw std::invalid_argument("wide-power owner must be 7..16");
    Z root;const auto dag=scalar_dag_degree(a,root);
    if(dag){extend(dag);Vector out(dag);Z factor(1);for(std::size_t end=dag;end;){const auto i=--end;mpz_mul(factor.v,factor.v,root.v);mpz_mul_ui(out[i].v,factor.v,detail::choose(static_cast<unsigned long>(dag),static_cast<unsigned long>(i)));if((dag-i)%2==0)mpz_neg(out[i].v,out[i].v);}return out;}
    for(unsigned shift=0;shift<=1;++shift){const auto rank=wide_detail::rank(a,shift);if(rank==static_cast<std::size_t>(-1))continue;extend(rank+1);
        Vector traces_a(rank+1),traces_b(rank),h(rank+1);mpz_set_ui(traces_a[0].v,static_cast<unsigned long>(a.n));mpz_set_ui(h[0].v,1);
        for(std::size_t j=1;j<=rank;++j)for(std::size_t i=0;i<a.n;++i)mpz_add(traces_a[j].v,traces_a[j].v,basis[j]->a[i*a.n+i].v);
        for(std::size_t k=1;k<=rank;++k)for(std::size_t j=0;j<=k;++j){if(!shift&&j!=k)continue;const auto scale=detail::choose(static_cast<unsigned long>(k),static_cast<unsigned long>(j));if(shift&&(k-j)%2)mpz_submul_ui(traces_b[k-1].v,traces_a[j].v,scale);else mpz_addmul_ui(traces_b[k-1].v,traces_a[j].v,scale);}
        /* Newton identities are small and signed; use the same term order in
           both languages so capped searches and persistent recipes agree. */
        for(std::size_t k=1;k<=rank;++k){mpz_set_ui(h[k].v,0);for(std::size_t i=1;i<=k;++i)mpz_submul(h[k].v,h[k-i].v,traces_b[i-1].v);if(!mpz_divisible_ui_p(h[k].v,static_cast<unsigned long>(k)))throw std::logic_error("nonintegral rank trace identity");mpz_divexact_ui(h[k].v,h[k].v,static_cast<unsigned long>(k));}
        const auto degree=rank+1;Vector polynomial_b(degree+1),polynomial(degree+1);for(std::size_t j=0;j<=rank;++j)polynomial_b[j+1]=h[rank-j];
        for(std::size_t j=0;j<=degree;++j)for(std::size_t k=j;k<=degree;++k){if(!shift&&j!=k)continue;const auto scale=detail::choose(static_cast<unsigned long>(k),static_cast<unsigned long>(j));if(shift&&(k-j)%2)mpz_submul_ui(polynomial[j].v,polynomial_b[k].v,scale);else mpz_addmul_ui(polynomial[j].v,polynomial_b[k].v,scale);}
        for(unsigned candidate=0;candidate<=1;++candidate)while(polynomial.size()>2){Vector quotient(polynomial.size()-1);quotient.back()=polynomial.back();for(std::size_t j=quotient.size()-1;j;){--j;quotient[j]=polynomial[j+1];if(candidate)mpz_add(quotient[j].v,quotient[j].v,quotient[j+1].v);}Z remainder=polynomial[0];if(candidate)mpz_add(remainder.v,remainder.v,quotient[0].v);if(mpz_sgn(remainder.v)||!wide_detail::annihilates(quotient,basis))break;polynomial=std::move(quotient);basis.resize(basis.size()-1);}
        return wide_detail::reduction(polynomial);
    }
    bool short_possible=true;const auto owner_bits=wide_detail::maximum_bits(a.a);extend(2);
    std::size_t dimension_bits=0;for(auto value=a.n-1;value;value>>=1)++dimension_bits;
    if(owner_bits+dimension_bits<=128){
        /* All I..A^4 entries then fit 512 bits, so the original scan cannot
           hit its 16384-bit caps. Independent degree-d constraints determine
           the only monic candidate; a failed full identity rules it out. */
        for(std::size_t degree=2;degree<=4;++degree){
            extend(degree+1);wide_detail::Echelon echelon;bool tested=false;
            for(std::size_t at=0;at<a.a.size();++at){bool occupied=false;for(std::size_t j=0;j<=degree;++j)if(mpz_sgn(basis[j]->a[at].v)){occupied=true;break;}if(!occupied)continue;
                Vector row;row.reserve(degree+1);for(std::size_t j=0;j<=degree;++j)row.push_back(basis[j]->a[at]);
                if(!echelon.add(std::move(row),degree))throw std::logic_error("bounded short relation overflow");
                if(echelon.rows.size()==degree){Vector polynomial;if(wide_detail::candidate(echelon,polynomial)&&wide_detail::annihilates(polynomial,basis)){basis.resize(polynomial.size()-1);return wide_detail::reduction(polynomial);}tested=true;break;}
            }
            if(!tested){Vector polynomial;if(wide_detail::candidate(echelon,polynomial)&&wide_detail::annihilates(polynomial,basis)){basis.resize(polynomial.size()-1);return wide_detail::reduction(polynomial);}}
        }
        extend(a.n);return modulus(a,basis);
    }
    for(std::size_t k=2;k<=4;++k){std::size_t sum_bits=0;for(std::size_t i=0;i<a.n;++i){Z sum;for(std::size_t j=0;j<a.n;++j)mpz_add(sum.v,sum.v,basis[k-1]->a[i*a.n+j].v);sum_bits=std::max(sum_bits,wide_detail::bits(sum));}if(sum_bits+owner_bits>wide_detail::bit_cap){short_possible=false;break;}extend(k+1);}
    if(short_possible){wide_detail::Echelon echelon;
        /* This bound implies all five powers have <=512-bit entries. Four
           exact eliminations then stay below the original 16384-bit cap. */
        const bool early=(owner_bits+dimension_bits)<=128;
        for(std::size_t at=0;at<a.a.size();++at){bool occupied=false;for(std::size_t j=0;j<5;++j)if(mpz_sgn(basis[j]->a[at].v)){occupied=true;break;}if(!occupied)continue;
            Vector row;row.reserve(5);for(std::size_t j=0;j<5;++j)row.push_back(basis[j]->a[at]);const auto prior=echelon.rows.size();if(!echelon.add(std::move(row),4)){short_possible=false;break;}
            if(early&&echelon.rows.size()>prior&&echelon.rows.size()>1){Vector polynomial;if(wide_detail::candidate(echelon,polynomial)&&wide_detail::annihilates(polynomial,basis)){basis.resize(polynomial.size()-1);return wide_detail::reduction(polynomial);}}
        }
        if(short_possible){Vector polynomial;if(wide_detail::candidate(echelon,polynomial)&&wide_detail::annihilates(polynomial,basis)){basis.resize(polynomial.size()-1);return wide_detail::reduction(polynomial);}}
    }
    extend(a.n);return modulus(a,basis);
}

template<class Basis> inline bool validate_annihilator(const Matrix&a,const Vector&reduction,const Basis&basis){
    const auto degree=reduction.size(),n=a.n;if(n<7||n>16||!degree||degree>n||basis.size()!=degree)return false;
    for(const auto&matrix:basis)if(!matrix||matrix->n!=n||matrix->a.size()!=n*n)return false;
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)if(mpz_cmp_ui(basis[0]->a[i*n+j].v,i==j?1:0))return false;
    for(std::size_t k=1;k<degree;++k)for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){Z value;for(std::size_t l=0;l<n;++l)mpz_addmul(value.v,a.a[i*n+l].v,basis[k-1]->a[l*n+j].v);if(mpz_cmp(value.v,basis[k]->a[i*n+j].v))return false;}
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){Z actual,expected;for(std::size_t l=0;l<n;++l)mpz_addmul(actual.v,a.a[i*n+l].v,basis.back()->a[l*n+j].v);for(std::size_t k=0;k<degree;++k)mpz_addmul(expected.v,reduction[k].v,basis[k]->a[i*n+j].v);if(mpz_cmp(actual.v,expected.v))return false;}return true;
}
} }
#endif
