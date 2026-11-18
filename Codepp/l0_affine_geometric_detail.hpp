/* Exact signs and first events of A + B*k + C*g^k, g >= 2. */
bool affine_bit_product(Z& out,const Z& a,const Z& b,std::size_t bits){
    if(bits&&nonzero(a)&&nonzero(b)){
        const auto a_bits=mpz_sizeinbase(a.v,2);
        if(a_bits>bits||mpz_sizeinbase(b.v,2)-1>bits-a_bits)return false;
    }
    mpz_mul(out.v,a.v,b.v);
    return !bits||mpz_sizeinbase(out.v,2)<=bits;
}

std::optional<Z> affine_power_in_bits(const Z& gain,const Z& count,std::size_t bits){
    const auto gain_bits=mpz_sizeinbase(gain.v,2);
    bool direct=!bits;
    if(bits){
        Z bound;
        set_size(bound,(bits-1)/(gain_bits-1));
        if(mpz_cmp(count.v,bound.v)>0)return std::nullopt;
        if(mpz_popcount(gain.v)==1){
            const auto shift=bits-1;
            if(shift<=std::numeric_limits<mp_bitcnt_t>::max()&&mpz_fits_ulong_p(count.v)){
                Z result;
                mpz_setbit(result.v,static_cast<mp_bitcnt_t>((gain_bits-1)*mpz_get_ui(count.v)));
                return result;
            }
        }
        set_size(bound,bits/gain_bits);
        direct=mpz_cmp(count.v,bound.v)<=0;
    }
    Z value(1);
    if(direct&&mpz_fits_ulong_p(count.v)){
        mpz_pow_ui(value.v,gain.v,mpz_get_ui(count.v));
        return value;
    }
    Z power=gain;
    const auto count_bits=mpz_sizeinbase(count.v,2);
    for(std::size_t j=0;j<count_bits;++j){
        if(mpz_tstbit(count.v,static_cast<mp_bitcnt_t>(j))&&
           !affine_bit_product(value,value,power,bits))return std::nullopt;
        if(j+1<count_bits&&!affine_bit_product(power,power,power,bits))return std::nullopt;
    }
    return value;
}

int affine_bit_sign(const Z& affine,const Z& c,const Z& gain,std::size_t k,int left,int right){
    const auto a_bits=mpz_sizeinbase(affine.v,2),c_bits=mpz_sizeinbase(c.v,2);
    const auto g_bits=mpz_sizeinbase(gain.v,2);
    if(c_bits>a_bits||k>(a_bits-c_bits)/(g_bits-1))return right;
    const auto room=a_bits-c_bits;
    const bool power_two=mpz_popcount(gain.v)==1;
    const auto shift=k*(g_bits-1);
    if(power_two?shift<room:room&&k<=(room-1)/g_bits)return left;
    if(power_two&&shift<=std::numeric_limits<mp_bitcnt_t>::max()){
        Z exponential;
        mpz_mul_2exp(exponential.v,c.v,static_cast<mp_bitcnt_t>(shift));
        const auto comparison=mpz_cmpabs(affine.v,exponential.v);
        return comparison<0?right:comparison>0?left:0;
    }

    // Divide the comparison target rather than materializing a larger product.
    Z threshold,divisor,index;
    mpz_abs(threshold.v,affine.v);
    mpz_abs(divisor.v,c.v);
    mpz_fdiv_q(threshold.v,threshold.v,divisor.v);
    if(!nonzero(threshold))return right;
    set_size(index,k);
    const auto power=affine_power_in_bits(gain,index,mpz_sizeinbase(threshold.v,2));
    if(!power)return right;
    const auto comparison=mpz_cmp(power->v,threshold.v);
    if(comparison)return comparison>0?right:left;
    return mpz_divisible_p(affine.v,c.v)?0:left;
}

int affine_geometric_sign(const Z& a,const Z& b,const Z& c,const Z& gain,std::size_t k){
    Z affine=a;
    if(k<=std::numeric_limits<unsigned long>::max())
        mpz_addmul_ui(affine.v,b.v,static_cast<unsigned long>(k));
    else{
        Z index;set_size(index,k);
        mpz_addmul(affine.v,b.v,index.v);
    }
    const int constant_sign=mpz_sgn(affine.v),growth_sign=mpz_sgn(c.v);
    if(!growth_sign)return constant_sign;
    if(!constant_sign||constant_sign==growth_sign)return growth_sign;
    return affine_bit_sign(affine,c,gain,k,constant_sign,growth_sign);
}

std::optional<Z> affine_geometric_event(const Z& a,const Z& b,const Z& c,const Z& gain,
                                        unsigned relation,const Z* limit){
    if(limit&&!nonzero(*limit))return std::nullopt;
    if(!nonzero(c)){
        if(linear_event(mpz_sgn(a.v),relation))return Z();
        if(!nonzero(b))return std::nullopt;
        Z date;
        if(relation==2)mpz_set_ui(date.v,1);
        else if(relation==3){
            if(mpz_sgn(a.v)==mpz_sgn(b.v)||!mpz_divisible_p(a.v,b.v))return std::nullopt;
            mpz_divexact(date.v,a.v,b.v);mpz_neg(date.v,date.v);
        }else{
            if(mpz_sgn(b.v)>=0)return std::nullopt;
            Z step;mpz_neg(step.v,b.v);
            if(relation==1)mpz_cdiv_q(date.v,a.v,step.v);
            else{mpz_fdiv_q(date.v,a.v,step.v);mpz_add_ui(date.v,date.v,1);}
        }
        if(limit&&mpz_cmp(date.v,limit->v)>=0)return std::nullopt;
        return date;
    }
    Z initial;
    mpz_add(initial.v,a.v,c.v);
    if(linear_event(mpz_sgn(initial.v),relation))return Z();
    Z multiplier;
    mpz_sub_ui(multiplier.v,gain.v,1);mpz_mul(multiplier.v,multiplier.v,c.v);
    const auto answer=[](std::size_t k){Z out;set_size(out,k);return out;};
    if(relation==2){
        Z difference;
        mpz_add(difference.v,b.v,multiplier.v);
        const unsigned long date=nonzero(difference)?1u:2u;
        return !limit||mpz_cmp_ui(limit->v,date)>0?std::optional<Z>(Z(date)):std::nullopt;
    }
    if(!nonzero(b)){
        Z bound;set_size(bound,mpz_sizeinbase(initial.v,2)+2);
        if(limit&&mpz_cmp(limit->v,bound.v)<=0)mpz_sub_ui(bound.v,limit->v,1);
        if(relation==3)return scalar_zero(initial,multiplier,gain,bound);
        if(mpz_sgn(multiplier.v)>=0)return std::nullopt;
        mpz_neg(multiplier.v,multiplier.v);
        Z target;
        if(relation==1)mpz_cdiv_q(target.v,initial.v,multiplier.v);
        else{mpz_fdiv_q(target.v,initial.v,multiplier.v);mpz_add_ui(target.v,target.v,1);}
        return sum_index(gain,target,bound);
    }
    Z initial_trend;
    mpz_add(initial_trend.v,b.v,multiplier.v);
    const auto first=mpz_sgn(initial_trend.v),growth=mpz_sgn(c.v);
    if(first*growth>=0&&(relation==3?mpz_sgn(initial.v)==growth:growth>0))
        return std::nullopt;
    const auto sign=[&](std::size_t k){return k?affine_geometric_sign(a,b,c,gain,k):mpz_sgn(initial.v);};
    // Past this index g^k dominates both the affine part and its difference.
    Z magnitude,step;
    mpz_abs(magnitude.v,a.v);mpz_abs(step.v,b.v);mpz_add(magnitude.v,magnitude.v,step.v);
    mpz_add_ui(magnitude.v,magnitude.v,1);
    const auto bits=mpz_sizeinbase(magnitude.v,2);
    if(bits>(std::numeric_limits<std::size_t>::max()-8)/2)
        throw std::length_error("affine geometric sign bound exceeds index width");
    std::size_t last=2*bits+8;
    if(limit&&mpz_cmp(limit->v,answer(last).v)<=0){
        Z end;mpz_sub_ui(end.v,limit->v,1);
        last=0;mpz_export(&last,nullptr,-1,sizeof(last),0,0,end.v);
    }
    const auto lower=[](std::size_t lo,std::size_t hi,const auto& test){
        while(lo<hi){const auto mid=lo+(hi-lo)/2;if(test(mid))hi=mid;else lo=mid+1;}
        return lo;
    };
    const auto trend=[&](std::size_t k){return affine_geometric_sign(b,Z(),multiplier,gain,k);};
    auto turn=last;
    if(first*mpz_sgn(c.v)<0&&trend(last)*first<=0)
        turn=lower(0,last,[&](auto k){return trend(k)*first<=0;});
    const auto interval=[&](std::size_t lo,std::size_t hi)->std::optional<Z>{
        const int x=sign(lo);
        if(linear_event(x,relation))return answer(lo);
        if(lo==hi)return std::nullopt;
        const int y=sign(hi);
        if(relation==3){
            if(x*y>0)return std::nullopt;
            const auto at=lower(lo+1,hi,[&](auto k){return x*sign(k)<=0;});
            return !sign(at)?std::optional<Z>(answer(at)):std::nullopt;
        }
        if(!linear_event(y,relation))return std::nullopt;
        return answer(lower(lo+1,hi,[&](auto k){return linear_event(sign(k),relation);}));
    };
    if(auto date=interval(0,turn))return date;
    return turn<last?interval(turn,last):std::nullopt;
}
