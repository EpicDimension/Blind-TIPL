#ifndef PID_L0_DOMINANT_ORDER_FIVE_HPP
#define PID_L0_DOMINANT_ORDER_FIVE_HPP

#include "d0.hpp"
#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <optional>
#include <utility>

namespace d0 { namespace l0_dominant {

using Factor = std::array<long,4>;
using QuarticFactor = std::array<long,5>;
using Seeds = std::array<Z,5>;
using Matrix = std::vector<Vector>;
constexpr unsigned long coefficient_limit = 1ul<<20;

struct OrderFive {
    static constexpr unsigned order=5;
    QuarticFactor factor{};
    std::array<long,5> recurrence;
    unsigned long radius, separation;
    unsigned degree;
    bool negative;
    unsigned char growth=0;

    constexpr unsigned period()const{return order-degree;}
};

struct Dyadic { Z num; unsigned long shift=0; };

inline Dyadic blend(const Dyadic& left,const Dyadic& right,unsigned long fraction,unsigned long bits){
    const auto shift=std::max(left.shift,right.shift);
    Z a,b;
    mpz_mul_2exp(a.v,left.num.v,shift-left.shift);
    mpz_mul_2exp(b.v,right.num.v,shift-right.shift);
    mpz_mul_ui(a.v,a.v,(1ul<<bits)-fraction);
    mpz_addmul_ui(a.v,b.v,fraction);
    const auto zeros=std::min<mp_bitcnt_t>(shift+bits,mpz_scan1(a.v,0));
    mpz_fdiv_q_2exp(a.v,a.v,zeros);
    return {std::move(a),shift+bits-zeros};
}

inline bool less(const Dyadic& a,const Dyadic& b){
    Z scaled;
    if(a.shift>=b.shift){
        mpz_mul_2exp(scaled.v,b.num.v,a.shift-b.shift);
        return mpz_cmp(a.num.v,scaled.v)<0;
    }
    mpz_mul_2exp(scaled.v,a.num.v,b.shift-a.shift);
    return mpz_cmp(scaled.v,b.num.v)<0;
}

template<std::size_t N>
std::array<Z,N> scale(const std::array<long,N>& factor,const Dyadic& radius){
    std::array<Z,N> out;
    for(unsigned long j=0;j<out.size();++j){
        mpz_pow_ui(out[j].v,radius.num.v,static_cast<unsigned long>(N-1)-j);
        mpz_mul_si(out[j].v,out[j].v,factor[j]);
        mpz_mul_2exp(out[j].v,out[j].v,radius.shift*j);
    }
    return out;
}

/* At a strict Schur step, q=(lead*p-constant*p*)/z has N(p)-1 inner
   roots when |lead|>|constant|, and degree-1-N(p) otherwise. */
template<std::size_t N>
std::optional<int> count_inside(const std::array<long,N>& factor,const Dyadic& radius){
    auto p=scale(factor,radius);
    int count=0,sign=1;
    for(int degree=static_cast<int>(N-1);degree>0;--degree){
        const auto comparison=mpz_cmpabs(p[0].v,p[degree].v);
        if(!comparison)return std::nullopt;
        if(comparison>0)count+=sign;
        else{count+=sign*(degree-1);sign=-sign;}
        std::array<Z,N> q;
        Z divisor;
        for(int j=0;j<degree;++j){
            mpz_mul(q[j].v,p[0].v,p[j].v);
            mpz_submul(q[j].v,p[degree].v,p[degree-j].v);
            mpz_gcd(divisor.v,divisor.v,q[j].v);
        }
        for(int j=0;j<degree;++j)mpz_divexact(p[j].v,q[j].v,divisor.v);
    }
    return count;
}

template<std::size_t N>
std::optional<std::pair<Dyadic,int>> probe(const std::array<long,N>& factor,const Dyadic& low,const Dyadic& high){
    constexpr std::pair<unsigned long,unsigned long> offsets[]={{1,1},{1,2},{3,2},{3,3},{5,3},
        {7,4},{9,4},{15,5},{17,5},{31,6},{33,6}};
    for(const auto& offset:offsets){
        auto at=blend(low,high,offset.first,offset.second);
        if(const auto count=count_inside(factor,at))return std::make_pair(std::move(at),*count);
    }
    return std::nullopt;
}

inline bool doubles(const Dyadic& large,const Dyadic& small,unsigned long exponent){
    Z a,b;
    mpz_pow_ui(a.v,large.num.v,exponent);
    mpz_pow_ui(b.v,small.num.v,exponent);
    mpz_mul_2exp(a.v,a.v,small.shift*exponent);
    mpz_mul_2exp(b.v,b.v,large.shift*exponent+1);
    return mpz_cmp(a.v,b.v)>=0;
}

template<std::size_t N>
std::optional<std::pair<unsigned long,bool>> separation(const std::array<long,N>& factor,unsigned long radius){
    constexpr auto degree=static_cast<int>(N-1);
    const Dyadic one{Z(1),0};
    auto low=one;
    Dyadic high{Z(radius+1),0},other,dominant;
    for(unsigned i=0;i<32;++i){
        auto found=probe(factor,low,high);
        if(!found)return std::nullopt;
        if(found->second==degree-1){other=found->first;dominant=std::move(found->first);break;}
        if(found->second==degree)high=std::move(found->first);
        else low=std::move(found->first);
    }
    if(!mpz_sgn(dominant.num.v))return std::nullopt;
    for(unsigned i=0;i<8;++i){
        if(auto point=probe(factor,low,other)){
            if(point->second==degree-1)other=std::move(point->first);
            else low=std::move(point->first);
        }
        if(auto point=probe(factor,dominant,high)){
            if(point->second==degree-1)dominant=std::move(point->first);
            else high=std::move(point->first);
        }
    }
    if(!less(other,dominant))return std::nullopt;
    unsigned long steps=1;
    while(!doubles(dominant,one,steps)||!doubles(dominant,other,steps)){
        steps*=2;
        if(steps>64)return std::nullopt;
    }
    auto p=scale(factor,dominant);
    Z sign;
    for(const auto& coefficient:p){
        mpz_neg(sign.v,sign.v);
        mpz_add(sign.v,sign.v,coefficient.v);
    }
    return std::make_pair(steps,(mpz_sgn(sign.v)>0)==bool(degree&1));
}

inline bool square_with_parity(std::int64_t delta,std::int64_t parity){
    if(delta<0)return false;
    // |a|, |b| <= 2^20, and |q| <= 256.
    std::int64_t low=0,high=1<<21;
    while(low<high){
        const auto middle=low+(high-low)/2;
        if(middle*middle<delta)low=middle+1;
        else high=middle;
    }
    return low*low==delta&&low%2==(parity<0?-parity:parity)%2;
}

template<std::size_t N>
bool irreducible(const std::array<long,N>& factor){
    if(factor[0]!=1)return false;
    for(unsigned i=1;i<factor.size();++i)
        if(factor[i]<-static_cast<long>(coefficient_limit)||factor[i]>static_cast<long>(coefficient_limit))return false;
    const auto last=factor.back();
    const auto constant=static_cast<unsigned long>(last<0?-last:last);
    if(!constant||constant>65536)return false;
    const auto small_root=[&](std::int64_t value){
        std::int64_t result=1;
        for(std::size_t i=1;i<N;++i)result=result*value+factor[i];
        return result==0;
    };
    const auto root=[&](std::int64_t value){
        if constexpr(N==4)return small_root(value);
        else{
            if(value>=-4096&&value<=4096)return small_root(value);
            Z result(1);
            for(std::size_t i=1;i<N;++i){
                mpz_mul_si(result.v,result.v,static_cast<long>(value));
                const auto coefficient=factor[i];
                if(coefficient>=0)mpz_add_ui(result.v,result.v,static_cast<unsigned long>(coefficient));
                else mpz_sub_ui(result.v,result.v,static_cast<unsigned long>(-coefficient));
            }
            return mpz_sgn(result.v)==0;
        }
    };
    for(unsigned long d=1;d*d<=constant;++d)if(constant%d==0){
        const auto left=static_cast<std::int64_t>(d),right=static_cast<std::int64_t>(constant/d);
        if(root(left)||root(-left)||(right!=left&&(root(right)||root(-right))))return false;
        if constexpr(N==5){
            const std::int64_t a=factor[1],b=factor[2],c=factor[3];
            for(const auto q:{left,-left}){
                const auto s=last/q;
                if(q==s){
                    if(c==a*q&&square_with_parity(a*a-4*(b-2*q),a))return false;
                }else{
                    const auto numerator=c-a*q,divisor=s-q;
                    if(numerator%divisor==0){
                        const auto p=numerator/divisor;
                        if(p*(a-p)+q+s==b)return false;
                    }
                }
            }
        }
    }
    return true;
}

template<std::size_t N>
std::optional<OrderFive> certify(const std::array<long,N>& factor){
    static_assert(N==4||N==5,"only order-five readers");
    if(!irreducible(factor))return std::nullopt;
    unsigned long radius=1;
    for(auto c:factor)radius=std::max(radius,1+static_cast<unsigned long>(c<0?-c:c));
    const auto geometry=separation(factor,radius);
    if(!geometry)return std::nullopt;
    OrderFive out{};
    std::copy(factor.begin(),factor.end(),out.factor.begin());
    out.degree=static_cast<unsigned>(N-1);
    out.radius=radius;
    out.separation=geometry->first;
    out.negative=geometry->second;
    if(*std::max_element(factor.begin()+1,factor.end())<=0)out.growth=1;
    else{
        long cumulative=0;
        out.growth=2;
        for(std::size_t j=1;j<N;++j){
            cumulative-=factor[j];
            if(cumulative<1){out.growth=0;break;}
        }
    }
    if(!out.growth){
        // Substitute nonnegative excesses v[j]-2*v[j-1].
        long carry=-1;
        out.growth=3;
        for(std::size_t j=1;j<N;++j){
            carry=2*carry-factor[j];
            if(carry<0){out.growth=0;break;}
        }
    }
    std::array<long,6> polynomial{};
    for(std::size_t j=0;j<N;++j){
        const auto coefficient=factor[N-1-j];
        polynomial[j+out.period()]+=coefficient;
        polynomial[j]-=coefficient;
    }
    for(std::size_t j=0;j<out.recurrence.size();++j)out.recurrence[j]=-polynomial[j];
    return out;
}

inline std::size_t bits(const Z& value){
    return mpz_sgn(value.v)?mpz_sizeinbase(value.v,2):0;
}

template<class Size>
constexpr Size saturated_add(Size left,Size right){
    constexpr auto max=std::numeric_limits<Size>::max();
    return left>max-right?max:static_cast<Size>(left+right);
}

template<class Size>
constexpr Size saturated_multiply(Size value,Size scale){
    constexpr auto max=std::numeric_limits<Size>::max();
    return scale&&value>max/scale?max:static_cast<Size>(value*scale);
}

struct CutoffOffsets { unsigned long delta, constant; };

constexpr CutoffOffsets cutoff_offsets(const OrderFive& proof){
    const unsigned long degree=proof.degree,period=proof.period();
    unsigned long root=0;
    for(auto radius=proof.radius;radius;radius>>=1)++root;
    const auto gap=root+1,degree_bits=degree==3?2ul:3ul;
    const auto divisor=period*root+1,pairs=degree*(degree-1)/2;
    const auto numerator=2*degree_bits+degree*root;
    const auto upper=numerator+(pairs-degree+1)*gap+(degree-1)*divisor;
    // Expand the numerator and amplitude bounds. The periodic envelope
    // already exceeds the envelope for the other growing modes.
    return {upper+degree_bits+(period-1)*root,3+(degree-1)*(numerator+gap)+divisor};
}

template<class Size>
constexpr Size clipped_index(std::uintmax_t value){
    return static_cast<Size>(std::min<std::uintmax_t>(value,std::numeric_limits<Size>::max()));
}

template<class Size>
constexpr Size cutoff_from_bits(const OrderFive& proof,Size delta,Size initial){
    const auto offsets=cutoff_offsets(proof);
    const auto envelope=std::max(initial,saturated_add(delta,clipped_index<Size>(offsets.delta)));
    const auto inverse=saturated_multiply(delta,clipped_index<Size>(proof.degree-1));
    const auto total=saturated_add(saturated_add(envelope,inverse),clipped_index<Size>(offsets.constant));
    return saturated_multiply(total,clipped_index<Size>(proof.separation));
}

template<class Size>
constexpr std::optional<Size> search_end(Size cutoff,bool other_parity,std::optional<Size> limit){
    const auto extension=static_cast<Size>(other_parity?2:1);
    if(cutoff>std::numeric_limits<Size>::max()-extension)return limit;
    const auto end=static_cast<Size>(cutoff+extension);
    return limit?std::min(*limit,end):end;
}

struct TailBits { std::size_t delta=0, initial=0; };

inline TailBits tail_bits(const OrderFive& proof,const Seeds& seeds){
    TailBits out;
    Z difference;
    const std::size_t degree=proof.degree,period=proof.period();
    for(std::size_t j=0;j<degree;++j){
        mpz_sub(difference.v,seeds[j+period].v,seeds[j].v);
        out.delta=std::max(out.delta,bits(difference));
    }
    if(out.delta)for(const auto& value:seeds)out.initial=std::max(out.initial,bits(value));
    return out;
}

template<class Size>
Z index_integer(Size value){
    Z out;
    if constexpr(sizeof(Size)<=sizeof(unsigned long))
        mpz_set_ui(out.v,static_cast<unsigned long>(value));
    else mpz_import(out.v,1,1,sizeof value,0,0,&value);
    return out;
}

template<class Size>
std::optional<Size> index_limit(mpz_srcptr limit){
    if(!limit||mpz_sizeinbase(limit,2)>static_cast<std::size_t>(std::numeric_limits<Size>::digits))return std::nullopt;
    if constexpr(sizeof(Size)<=sizeof(unsigned long))
        return static_cast<Size>(mpz_get_ui(limit));
    else{
        Size value=0;
        mpz_export(&value,nullptr,1,sizeof value,0,0,limit);
        return value;
    }
}

inline Z wide_end(const OrderFive& proof,TailBits bound,bool other_parity,mpz_srcptr limit){
    const auto offsets=cutoff_offsets(proof);
    auto initial=index_integer(bound.initial),delta=index_integer(bound.delta);
    Z end;
    mpz_add_ui(end.v,delta.v,offsets.delta);
    if(mpz_cmp(end.v,initial.v)<0)mpz_swap(end.v,initial.v);
    mpz_addmul_ui(end.v,delta.v,proof.degree-1);
    mpz_add_ui(end.v,end.v,offsets.constant);
    mpz_mul_ui(end.v,end.v,proof.separation);
    mpz_add_ui(end.v,end.v,other_parity?2:1);
    if(limit&&mpz_cmp(limit,end.v)<0)mpz_set(end.v,limit);
    return end;
}

inline void add_multiple(mpz_ptr sum,mpz_srcptr value,long coefficient){
    if(coefficient>0)mpz_addmul_ui(sum,value,static_cast<unsigned long>(coefficient));
    else if(coefficient<0)mpz_submul_ui(sum,value,static_cast<unsigned long>(-coefficient));
}

inline bool moves_away(const OrderFive& proof,const Seeds& seeds,bool rising,std::size_t pos=0){
    const auto at=[&](std::size_t k){return seeds[(pos+k)%seeds.size()].v;};
    if(proof.growth==1){
        for(std::size_t k=0;k<proof.degree;++k){
            const auto direction=mpz_cmp(at(k+proof.period()),at(k));
            if(rising?direction<0:direction>0)return false;
        }
        return true;
    }
    if(proof.growth>=2){
        Z previous,following;
        for(std::size_t k=0;k<proof.degree;++k){
            const auto a=at(k),b=at(k+proof.period());
            mpz_sub(following.v,rising?b:a,rising?a:b);
            if(mpz_cmp(following.v,previous.v)<0)return false;
            mpz_swap(following.v,previous.v);
            if(proof.growth==3)mpz_mul_2exp(previous.v,previous.v,1);
        }
        return true;
    }
    return false;
}

inline bool quick_no_stop(const OrderFive& proof,const Seeds& seeds,std::size_t pos=0){
    if(std::all_of(seeds.begin(),seeds.end(),[](const Z& z){return mpz_odd_p(z.v);}))
        return true; // The recurrence coefficients sum to one.
    const auto sign=mpz_sgn(seeds[pos].v);
    return sign&&std::all_of(seeds.begin(),seeds.end(),[&](const Z& z){return mpz_sgn(z.v)==sign;})&&
        moves_away(proof,seeds,sign>0,pos);
}

/* Sufficient proof, independent of the requested horizon. */
inline bool stop_absent(const OrderFive& proof,const Seeds& seeds){
    if(std::any_of(seeds.begin(),seeds.end(),[](const Z& z){return !mpz_sgn(z.v);}))return false;
    if(quick_no_stop(proof,seeds))return true;
    for(std::size_t k=0;k<proof.degree;++k)
        if(mpz_cmp(seeds[k+proof.period()].v,seeds[k].v))return false;
    return true;
}

inline std::optional<Seeds> normalize_twos(const Seeds& seeds){
    if(std::none_of(seeds.begin(),seeds.end(),[](const Z& value){return bits(value)>=256;}))
        return std::nullopt;
    constexpr auto max=std::numeric_limits<mp_bitcnt_t>::max();
    auto shift=max;
    for(const auto& value:seeds){
        if(mpz_sgn(value.v))shift=std::min(shift,mpz_scan1(value.v,0));
        if(shift<32)return std::nullopt;
    }
    if(shift==max)return std::nullopt;
    Seeds scaled;
    for(std::size_t k=0;k<seeds.size();++k)
        mpz_tdiv_q_2exp(scaled[k].v,seeds[k].v,shift);
    return scaled;
}

/* An exclusive limit. Relations are GE, GT, EQ and STOP in that order. */
template<class Index=std::size_t>
std::optional<Z> first(const OrderFive& proof,const Seeds& seeds,unsigned relation,mpz_srcptr limit=nullptr){
    if(limit&&mpz_sgn(limit)<=0)return std::nullopt;
    const auto bad=[&](const Z& value){
        const auto sign=mpz_sgn(value.v);
        return relation==0?sign<0:relation==1?sign<=0:relation==2?sign!=0:sign==0;
    };
    const auto exclusive=index_limit<Index>(limit);
    for(std::size_t k=0;k<seeds.size()&&(!exclusive||k<*exclusive);++k)
        if(bad(seeds[k]))return Z(static_cast<unsigned long>(k));
    if(relation==2||(exclusive&&*exclusive<=seeds.size()))return std::nullopt;
    const bool stop=relation==3;
    if(stop?quick_no_stop(proof,seeds):moves_away(proof,seeds,true))return std::nullopt;
    auto scaled=(!exclusive||*exclusive>16)?normalize_twos(seeds):std::nullopt;
    if(scaled&&stop&&quick_no_stop(proof,*scaled))return std::nullopt;
    const auto bound=tail_bits(proof,scaled?*scaled:seeds);
    if(!bound.delta)return std::nullopt;
    const bool other_parity=proof.negative&&!stop;
    const auto cutoff=cutoff_from_bits(proof,clipped_index<Index>(bound.delta),clipped_index<Index>(bound.initial));
    const auto end=search_end(cutoff,other_parity,exclusive);
    auto ring=scaled?std::move(*scaled):seeds;
    Z following;
    std::size_t pos=0;
    const auto next=[&](){
        mpz_set_ui(following.v,0);
        for(std::size_t j=0;j<ring.size();++j)
            add_multiple(following.v,ring[(pos+j)%ring.size()].v,proof.recurrence[j]);
        if(bad(following))return true;
        mpz_swap(ring[pos].v,following.v);
        pos=(pos+1)%ring.size();
        return false;
    };
    const auto stable=[&](){
        return stop?quick_no_stop(proof,ring,pos):moves_away(proof,ring,true,pos);
    };
    if(end){
        auto checkpoint=static_cast<Index>(7);
        for(auto k=static_cast<Index>(ring.size());k<*end;++k){
            if(next())return index_integer(k);
            if(proof.growth&&k==checkpoint){
                if(stable())return std::nullopt;
                checkpoint=saturated_add(checkpoint,saturated_add(checkpoint,static_cast<Index>(1)));
            }
        }
    }else{
        // The certified bound exceeds the machine index. Keep both the
        // exclusive horizon and the date exact even in a narrow build.
        const auto wide=wide_end(proof,bound,other_parity,limit);
        Z checkpoint(7);
        for(Z k(OrderFive::order);mpz_cmp(k.v,wide.v)<0;mpz_add_ui(k.v,k.v,1)){
            if(next())return k;
            if(proof.growth&&!mpz_cmp(k.v,checkpoint.v)){
                if(stable())return std::nullopt;
                mpz_mul_2exp(checkpoint.v,checkpoint.v,1);
                mpz_add_ui(checkpoint.v,checkpoint.v,1);
            }
        }
    }
    return std::nullopt;
}

template<std::size_t N>
std::optional<std::array<long,N>> relation(const std::array<Matrix,5>& columns){
    constexpr auto degree=N-1;
    std::array<std::array<Z,N>,degree> pivots;
    const auto n=columns[0].size();
    std::size_t rank=0;
    for(std::size_t i=0;i<n&&rank<degree;++i)for(std::size_t j=0;j<n&&rank<degree;++j){
        std::array<Z,N> row;
        for(std::size_t k=0;k<N;++k)row[k]=columns[k][i][j];
        bool independent=false;
        for(std::size_t k=0;k<degree;++k){
            if(!mpz_sgn(row[k].v))continue;
            const auto& pivot=pivots[k];
            if(!mpz_sgn(pivot[k].v)){
                pivots[k]=std::move(row);
                ++rank;
                independent=true;
                break;
            }
            Z common,left,right;
            mpz_gcd(common.v,pivot[k].v,row[k].v);
            mpz_divexact(left.v,pivot[k].v,common.v);
            mpz_divexact(right.v,row[k].v,common.v);
            mpz_set_ui(common.v,0);
            for(std::size_t t=k+1;t<N;++t){
                mpz_mul(row[t].v,row[t].v,left.v);
                mpz_submul(row[t].v,pivot[t].v,right.v);
                mpz_gcd(common.v,common.v,row[t].v);
            }
            if(mpz_cmp_ui(common.v,1)>0)
                for(std::size_t t=k+1;t<N;++t)mpz_divexact(row[t].v,row[t].v,common.v);
        }
        if(!independent&&mpz_sgn(row[degree].v))return std::nullopt;
    }
    if(rank!=degree)return std::nullopt;
    std::array<long,N> factor{1};
    for(std::size_t k=degree;k>0;--k){
        const auto& pivot=pivots[k-1];
        auto target=pivot[degree];
        for(std::size_t j=k;j<degree;++j)add_multiple(target.v,pivot[j].v,factor[degree-j]);
        if(!mpz_divisible_p(target.v,pivot[k-1].v))return std::nullopt;
        mpz_divexact(target.v,target.v,pivot[k-1].v);
        if(mpz_cmpabs_ui(target.v,(N==4?1u:2u)*coefficient_limit)>0)return std::nullopt;
        factor[N-k]=-mpz_get_si(target.v);
    }
    Z result;
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j){
        result=columns[degree][i][j];
        for(std::size_t k=0;k<degree;++k)add_multiple(result.v,columns[k][i][j].v,factor[degree-k]);
        if(mpz_sgn(result.v))return std::nullopt;
    }
    return factor;
}

/* The caller supplies checked matrix products under its normal Work budget. */
template<class Multiply>
std::optional<OrderFive> infer(const Matrix& matrix,const Multiply& multiply){
    const auto n=matrix.size();
    if(n<3)return std::nullopt;
    const auto square=multiply(matrix,matrix);
    Matrix warm=(n&1)?matrix:Matrix(n,Vector(n)),power=square;
    if(!(n&1))for(std::size_t j=0;j<n;++j)mpz_set_ui(warm[j][j].v,1);
    for(auto k=n/2;k;){
        if(k&1)warm=multiply(power,warm);
        k>>=1;
        if(k)power=multiply(power,power);
    }
    std::array<Matrix,5> columns;
    columns[0]=multiply(warm,matrix);
    for(std::size_t i=0;i<n;++i)for(std::size_t j=0;j<n;++j)
        mpz_sub(columns[0][i][j].v,columns[0][i][j].v,warm[i][j].v);
    for(std::size_t k=1;k<4;++k)columns[k]=multiply(matrix,columns[k-1]);
    if(const auto cubic=relation<4>(columns))return certify(*cubic);
    if(n<4)return std::nullopt;
    columns[4]=multiply(matrix,columns[3]);
    const auto quartic=relation<5>(columns);
    if(!quartic)return std::nullopt;
    // A simple -1 factor is part of a cubic reader's period-two background.
    const auto p=(*quartic)[1]-1;
    const auto q=(*quartic)[2]-p;
    const auto r=(*quartic)[3]-q;
    if(r==quartic->back())return certify(Factor{1,p,q,r});
    return certify(*quartic);
}

} }
#endif
