/* A certified reader on a fixed parity has two positive conjugate modes.
   Arithmetic is in Z[z]/(z²-trace*z+product); signs never use floating point. */
bool linear_event(int sign,unsigned relation);
struct Algebraic {
    unsigned long trace=0,product=0,discriminant=0,root=0,separation=0;
};

int radical_sign(const Z&a,const Z&b,unsigned long discriminant){
    const int sa=mpz_sgn(a.v),sb=mpz_sgn(b.v);
    if(!sa||!sb||sa==sb)return sa?sa:sb;
    Z p,q;mpz_mul(p.v,a.v,a.v);mpz_mul(q.v,b.v,b.v);mpz_mul_ui(q.v,q.v,discriminant);
    return sa*((mpz_cmp(p.v,q.v)>0)-(mpz_cmp(p.v,q.v)<0));
}

Algebraic algebraic_parameters(int a,int b){
    Algebraic out;
    out.trace=static_cast<unsigned long>(a*a+2*b);
    out.product=static_cast<unsigned long>(b*b);
    out.discriminant=out.trace*out.trace-4*out.product;
    while(out.root*out.root<=out.discriminant)++out.root;
    Z u(1),v;
    for(unsigned long m=1;m<=64;++m){
        Z next_u,next_v;
        mpz_mul_ui(next_u.v,u.v,out.trace);mpz_addmul_ui(next_u.v,v.v,out.discriminant);
        mpz_mul_ui(next_v.v,v.v,out.trace);mpz_add(next_v.v,next_v.v,u.v);
        u=std::move(next_u);v=std::move(next_v);
        Z comparison,scaled;
        mpz_setbit(comparison.v,m+1);mpz_sub(comparison.v,u.v,comparison.v);
        mpz_mul_ui(scaled.v,v.v,3);
        if(radical_sign(comparison,v,out.discriminant)>=0){
            mpz_neg(comparison.v,u.v);
            if(radical_sign(comparison,scaled,out.discriminant)>=0){
                out.separation=m;break;
            }
        }
    }
    if(!out.separation)throw std::logic_error("algebraic separation certificate failed");
    return out;
}

using AlgebraPair=std::pair<Z,Z>;
AlgebraPair algebra_multiply(const Algebraic&p,const AlgebraPair&a,const AlgebraPair&b){
    AlgebraPair out;
    Z quadratic;
    mpz_mul(quadratic.v,a.second.v,b.second.v);
    mpz_mul(out.first.v,a.first.v,b.first.v);mpz_submul_ui(out.first.v,quadratic.v,p.product);
    mpz_mul(out.second.v,a.first.v,b.second.v);
    mpz_addmul(out.second.v,a.second.v,b.first.v);mpz_addmul_ui(out.second.v,quadratic.v,p.trace);
    return out;
}

Z algebra_power_value(const Algebraic&p,const Z&v0,const Z&v1,mpz_srcptr exponent){
    if(!nonzero(v0)&&!nonzero(v1))return Z();
    AlgebraPair accum{Z(1),Z()},power{Z(),Z(1)};
    const auto bits=mpz_sizeinbase(exponent,2);
    for(std::size_t i=0;i<bits;++i){
        if(mpz_tstbit(exponent,static_cast<mp_bitcnt_t>(i)))accum=algebra_multiply(p,accum,power);
        if(i+1<bits)power=algebra_multiply(p,power,power);
    }
    Z out;
    mpz_mul(out.v,accum.first.v,v0.v);mpz_addmul(out.v,accum.second.v,v1.v);
    return out;
}

struct AlgebraSamples {Z constant,w0,w1;long divider=0;};
AlgebraSamples algebra_samples(const Algebraic&p,const Z&u0,const Z&u1,const Z&u2){
    AlgebraSamples s;
    s.divider=1-static_cast<long>(p.trace)+static_cast<long>(p.product);
    s.constant=u2;mpz_submul_ui(s.constant.v,u1.v,p.trace);mpz_addmul_ui(s.constant.v,u0.v,p.product);
    mpz_mul_si(s.w0.v,u0.v,s.divider);mpz_sub(s.w0.v,s.w0.v,s.constant.v);
    mpz_mul_si(s.w1.v,u1.v,s.divider);mpz_sub(s.w1.v,s.w1.v,s.constant.v);
    return s;
}
Z algebra_value(const Algebraic&p,const AlgebraSamples&s,mpz_srcptr exponent){
    auto value=algebra_power_value(p,s.w0,s.w1,exponent);
    mpz_add(value.v,value.v,s.constant.v);
    const auto divisor=static_cast<unsigned long>(s.divider<0?-s.divider:s.divider);
    mpz_divexact_ui(value.v,value.v,divisor);
    if(s.divider<0)mpz_neg(value.v,value.v);
    return value;
}

std::size_t algebra_scale_bits(const Algebraic&p,const Z&v0,const Z&v1){
    Z scale,extra;
    mpz_mul_2exp(scale.v,v1.v,1);mpz_submul_ui(scale.v,v0.v,p.trace);mpz_abs(scale.v,scale.v);
    mpz_abs(extra.v,v0.v);mpz_addmul_ui(scale.v,extra.v,p.root);
    return mpz_sizeinbase(scale.v,2);
}

template<class Predicate> std::size_t algebra_first(std::size_t lo,std::size_t hi,const Predicate&test){
    while(lo<hi){
        const auto middle=lo+(hi-lo)/2;
        if(test(middle))hi=middle;else lo=middle+1;
    }
    return lo;
}

/* The integer norm bounds the dominant conjugate away from zero.
   After the separation bound the sign is fixed. The slope has at most
   one crossing; search each monotone segment and check zeros exactly. */
std::optional<std::size_t> algebraic_event(const Algebraic&p,const Z&u0,const Z&u1,const Z&u2,
                                           unsigned relation,std::optional<std::size_t>limit,bool*absent){
    const auto no_event=[&]()->std::optional<std::size_t>{if(absent)*absent=true;return std::nullopt;};
    if(relation==2){
        if(nonzero(u0))return 0;
        if(nonzero(u1))return 1;
        if(nonzero(u2))return 2;
        return no_event();
    }
    const auto bad=[&](const Z&z){return linear_event(mpz_sgn(z.v),relation);};
    if(bad(u0))return 0;
    const auto s=algebra_samples(p,u0,u1,u2);
    if(!nonzero(s.w0)&&!nonzero(s.w1))return no_event();
    Z v0,v1,coefficient;
    mpz_sub(v0.v,u1.v,u0.v);mpz_sub(v1.v,u2.v,u1.v);
    mpz_mul_2exp(coefficient.v,v1.v,1);mpz_submul_ui(coefficient.v,v0.v,p.trace);
    const auto final_slope=radical_sign(coefficient,v0,p.discriminant);
    const auto start_slope=nonzero(v0)?mpz_sgn(v0.v):mpz_sgn(v1.v);
    if(!final_slope||!start_slope)throw std::logic_error("nonconstant algebraic reader lost its slope");
    // Positive roots make the slope sign change at most once.
    if(start_slope==final_slope&&start_slope==(relation==3?mpz_sgn(u0.v):1))return no_event();
    const auto bits=algebra_scale_bits(p,s.w0,s.w1);
    Z constant;
    mpz_abs(constant.v,s.constant.v);mpz_mul_ui(constant.v,constant.v,4*p.root);mpz_add_ui(constant.v,constant.v,1);
    auto bound=p.separation*std::max(2*bits+2,bits+mpz_sizeinbase(constant.v,2)+2);
    std::size_t turning=0;
    if(start_slope!=final_slope){
        const auto turning_bound=p.separation*(2*algebra_scale_bits(p,v0,v1)+2);
        bound=std::max(bound,turning_bound);
        const auto hi=limit?std::min(turning_bound,*limit):turning_bound;
        const auto changed=[&](std::size_t k){
            Z exponent;set_size(exponent,k);
            const auto delta=algebra_power_value(p,v0,v1,exponent.v);
            return mpz_sgn(delta.v)!=start_slope;
        };
        const std::size_t lo=nonzero(v0)?0:1;
        if(hi>=lo&&changed(hi))turning=algebra_first(lo,hi,changed);
    }
    const bool complete=!limit||bound<=*limit;
    if(limit)bound=std::min(bound,*limit);
    const auto value=[&](std::size_t k){Z at;set_size(at,k);return algebra_value(p,s,at.v);};
    const std::size_t corners[]={0,turning?turning:bound,bound};
    for(unsigned i=0;i<2;++i){
        const auto lo=corners[i],hi=corners[i+1];
        const auto left=value(lo);
        if(bad(left))return lo;
        if(lo==hi)continue;
        const auto right=value(hi);
        if(relation==3){
            const auto polarity=mpz_sgn(left.v);
            if(mpz_sgn(right.v)*polarity<=0){
                const auto first=algebra_first(lo+1,hi,[&](auto k){
                    const auto candidate=value(k);return mpz_sgn(candidate.v)*polarity<=0;
                });
                if(!nonzero(value(first)))return first;
            }
        }else if(bad(right))return algebra_first(lo+1,hi,[&](auto k){return bad(value(k));});
    }
    return complete?no_event():std::nullopt;
}
