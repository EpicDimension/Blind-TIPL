/* Query-only scalar recovery. Kept after the hot kernels in this translation
   unit so large modular operations do not enter literal-path inline budgets. */
Z sum_mod(const Z&factor,const Z&count,const Z&m){Z out;if(!nonzero(count)||mpz_cmp_ui(m.v,1)==0)return out;
    if(!nonzero(factor)){mpz_set_ui(out.v,1);mpz_mod(out.v,out.v,m.v);return out;}
    if(mpz_cmp_ui(factor.v,1)==0){mpz_mod(out.v,count.v,m.v);return out;}
    const Z*gain=&factor;Z reduced;if(mpz_cmp(factor.v,m.v)>=0){mpz_mod(reduced.v,factor.v,m.v);gain=&reduced;}
    if(!nonzero(*gain)){mpz_set_ui(out.v,1);return out;}
    if(mpz_cmp_ui(gain->v,1)==0){mpz_mod(out.v,count.v,m.v);return out;}
    Z exponent;mpz_srcptr at=count.v;const bool binary_modulus=mpz_popcount(m.v)==1;
    if(binary_modulus){const auto bits=mpz_scan1(m.v,0);
        // Even gains eventually vanish modulo 2^bits, and gain-1 is odd.
        // For odd gains, S(2u)=(1+gain^u)S(u) proves S(2^bits)=0 modulo
        // 2^bits, hence the exponent can be reduced by that exact period.
        if(mpz_even_p(gain->v)){const auto valuation=mpz_scan1(gain->v,0);Z threshold;set_size(threshold,static_cast<std::size_t>(bits/valuation+(bits%valuation!=0)));
            if(mpz_cmp(count.v,threshold.v)>=0){Z denominator=*gain;mpz_sub_ui(denominator.v,denominator.v,1);if(!mpz_invert(out.v,denominator.v,m.v))throw std::logic_error("even geometric denominator is not invertible");mpz_sub(out.v,m.v,out.v);return out;}}
        else if(mpz_sizeinbase(count.v,2)>bits){mpz_fdiv_r_2exp(exponent.v,count.v,bits);at=exponent.v;if(mpz_sgn(at)==0)return out;}
    }
    if(mpz_fits_ulong_p(at)){const auto count_small=mpz_get_ui(at);const auto gain_bits=mpz_sizeinbase(gain->v,2),exact_bits=mpz_sizeinbase(m.v,2)-1;
        if(count_small<=exact_bits/gain_bits){mpz_pow_ui(out.v,gain->v,count_small);mpz_sub_ui(out.v,out.v,1);Z denominator=*gain;mpz_sub_ui(denominator.v,denominator.v,1);mpz_divexact(out.v,out.v,denominator.v);return out;}
        if(count_small<=65536){Z power=*gain,part(1),acc_power(1),e,tmp;mpz_set(e.v,at);
            while(nonzero(e)){if(mpz_odd_p(e.v)){mpz_mul(tmp.v,acc_power.v,part.v);mpz_add(out.v,out.v,tmp.v);mpz_mod(out.v,out.v,m.v);mpz_mul(acc_power.v,acc_power.v,power.v);mpz_mod(acc_power.v,acc_power.v,m.v);}
                mpz_fdiv_q_2exp(e.v,e.v,1);if(!nonzero(e))break;mpz_mul(tmp.v,power.v,part.v);mpz_add(part.v,part.v,tmp.v);mpz_mod(part.v,part.v,m.v);mpz_mul(power.v,power.v,power.v);mpz_mod(power.v,power.v,m.v);}return out;}
    }
    // S_gain is a polynomial in gain. Lift the modulus by gain-1 so one
    // optimized GMP modular power yields an exact quotient, including zero
    // residues, without constructing an unbounded integer power.
    Z denominator=*gain,modulus;mpz_sub_ui(denominator.v,denominator.v,1);mpz_mul(modulus.v,m.v,denominator.v);mpz_powm(out.v,gain->v,at,modulus.v);mpz_sub_ui(out.v,out.v,1);mpz_divexact(out.v,out.v,denominator.v);mpz_mod(out.v,out.v,m.v);return out;
}
Vector recover_cal(const CalWord&word,const Vector&synthetic,const Z&count,const Z&mask,const Z&cap){
    Vector out(word.width);if(!nonzero(count)){for(std::size_t j=0;j<word.width;++j)if(!bit(mask,j))out[j]=synthetic[j];return out;}
    Z modulus;mpz_setbit(modulus.v,static_cast<mp_bitcnt_t>(mpz_sgn(cap.v)?mpz_sizeinbase(cap.v,2):0));
    bool scalar=true;for(std::size_t j=0;j<word.width;++j)if(!bit(mask,j)&&(!word.outputs[j]||mpz_cmp_ui(count.v,static_cast<unsigned long>(word.outputs[j]->warm))<0)){scalar=false;break;}
    if(!scalar){auto values=mod_apply(word.matrix.materialize(),synthetic,count,modulus);for(std::size_t j=0;j<word.width;++j)if(!bit(mask,j))out[j]=std::move(values[j]);return out;}
    struct Sum {const Clock*clock;Z value;};std::optional<Sum> first;std::vector<Sum> others;
    for(std::size_t j=0;j<word.width;++j){if(bit(mask,j))continue;const auto&clock=*word.outputs[j];auto a=dot(clock.bases[0],synthetic),d=dot(clock.drifts[0],synthetic);
        if(!nonzero(d)){mpz_mod(out[j].v,a.v,modulus.v);continue;}
        auto match=[&](const Sum&known){return clock.warm==known.clock->warm&&equal(clock.factor,known.clock->factor);};
        const Z*sum=first&&match(*first)?&first->value:nullptr;if(!sum)for(const auto&known:others)if(match(known)){sum=&known.value;break;}
        if(!sum){Z k=count;mpz_sub_ui(k.v,k.v,static_cast<unsigned long>(clock.warm));auto value=sum_mod(clock.factor,k,modulus);if(!first){first.emplace(Sum{&clock,std::move(value)});sum=&first->value;}else{others.push_back(Sum{&clock,std::move(value)});sum=&others.back().value;}}
        mpz_mul(out[j].v,d.v,sum->v);mpz_add(out[j].v,out[j].v,a.v);mpz_mod(out[j].v,out[j].v,modulus.v);
    }return out;
}
