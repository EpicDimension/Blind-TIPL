#ifndef PID_L0_DYNAMIC_HPP
#define PID_L0_DYNAMIC_HPP

#include "d0.hpp"
#include <algorithm>
#include <array>
#include <deque>
#include <limits>
#include <stdexcept>
#include <utility>

namespace d0::l0_dynamic {

enum class Status { up_to, found, never };
struct Limits {
    std::size_t work=65536, power_bits=1048576, temp_bytes=4u<<20;
    std::size_t idle=32, max_period=16, max_degree=6, max_jumps=256;
    unsigned ray_prefix=0,ray_period=0;
    bool ray_only=false;
};
struct Outcome {
    Vector values;
    Z steps, jumped_passes;
    Status status=Status::up_to;
    bool complete=false, has_values=true;
    std::size_t literal_passes=0, jumps=0, polynomial=0, permanent=0, cycles=0;
    unsigned ray_prefix=0,ray_period=0;
};

namespace detail {
using Policy=std::vector<unsigned char>;
using Table=std::vector<Vector>;
inline int sign(const Z& x) { return mpz_sgn(x.v); }
inline int cmp(const Z& a,const Z& b) { return mpz_cmp(a.v,b.v); }
inline std::size_t bits(const Z& x) { return sign(x)?mpz_sizeinbase(x.v,2):0; }
inline Z sub(const Z& a,const Z& b) { Z x;mpz_sub(x.v,a.v,b.v);return x; }
inline Z next(const Z& a) { Z x;mpz_add_ui(x.v,a.v,1);return x; }
inline Z prev(const Z& a) { Z x;mpz_sub_ui(x.v,a.v,1);return x; }
inline bool zero(const Vector& x) { return std::all_of(x.begin(),x.end(),[](const Z& v){return !sign(v);}); }
inline std::size_t footprint(const Vector& x) {
    std::size_t n=x.size()*(sizeof(Z)+sizeof(mp_limb_t));
    for(const auto& a:x) n+=bits(a)/8;
    return n;
}
struct Decline {};
struct Budget {
    const Limits& limits;
    std::size_t left;
    void charge(std::size_t count=1) {
        if(count>left) throw Decline{};
        left-=count;
    }
    void size(std::size_t n) const { if(n>limits.power_bits) throw Decline{}; }
    void memory(std::size_t bytes) const { if(bytes>limits.temp_bytes/8) throw Decline{}; }
    void product(const Z& a,const Z& b) {
        const auto ab=bits(a),bb=bits(b);
        if(!ab||!bb) return;
        size(ab);size(bb);
        if(ab>limits.power_bits-(bb-1)) throw Decline{};
        charge(1+std::max(ab,bb)/256);
    }
    void cells(std::size_t rows,std::size_t width,std::size_t nbits) const {
        const auto bytes=sizeof(Z)+sizeof(mp_limb_t)+(nbits/8);
        if(rows&&width>(limits.temp_bytes/2/bytes)/rows) throw Decline{};
    }
};

inline void literal(const std::vector<pid_row>& rows,Vector& x,Policy* policy=nullptr) {
    Z amount;
    for(const auto& row:rows) {
        unsigned char code=2;
        if(row.size[1]&&!sign(x[row.variable[1][0]])) code=0;
        else if(row.size[1]==2&&!sign(x[row.variable[1][1]])) code=5;
        else {
            auto a=row.variable[0][0];
            if(row.size[0]==2) {
                auto b=row.variable[0][1];
                if(cmp(x[b],x[a])<0) {
                    code=sign(x[b])?4:6;
                    std::swap(a,b);
                } else code=sign(x[a])?3:1;
                if(code==3||code==4) mpz_sub(x[b].v,x[b].v,x[a].v);
            } else if(!sign(x[a])) code=1;
            if(code>=2&&code<=4) {
                mpz_swap(amount.v,x[a].v);mpz_set_ui(x[a].v,0);
                for(unsigned j=0;j<row.size[2];++j) {
                    auto& target=x[row.variable[2][j]];
                    mpz_add(target.v,target.v,amount.v);
                }
            }
        }
        if(policy) policy->push_back(code);
    }
}

struct Ignore { void operator()(unsigned,const Z&) const {} };
template<class Read> void force_row(const pid_row& row,unsigned char code,Vector& x,
                                    Z& amount,Z& difference,Read&& read) {
    if(code==0) { read(0,x[row.variable[1][0]]);return; }
    if(code==5) { read(1,x[row.variable[1][0]]);read(0,x[row.variable[1][1]]);return; }
    for(unsigned j=0;j<row.size[1];++j) read(1,x[row.variable[1][j]]);
    auto a=row.variable[0][0];
    if(code==1) { read(0,x[a]);return; }
    if(code==2) read(1,x[a]);
    else {
        auto b=row.variable[0][1];
        if(code==6) { read(0,x[b]);read(1,x[a]);return; }
        if(code==4) std::swap(a,b);
        read(1,x[a]);
        mpz_sub(difference.v,x[b].v,x[a].v);
        read(code==3?2u:1u,difference);
        mpz_swap(x[b].v,difference.v);
    }
    mpz_swap(amount.v,x[a].v);mpz_set_ui(x[a].v,0);
    for(unsigned j=0;j<row.size[2];++j) {
        auto& target=x[row.variable[2][j]];
        mpz_add(target.v,target.v,amount.v);
    }
}
template<class Read> void force_pass(const std::vector<pid_row>& rows,const Policy& policy,
                                     std::size_t offset,Vector& x,Read&& read,Budget& budget) {
    budget.charge(rows.size());
    Z amount,difference;
    for(const auto& row:rows) force_row(row,policy[offset++],x,amount,difference,read);
}

inline Z value(const Vector& c,std::size_t skip,const Z& k,Budget& budget) {
    Z out;
    for(std::size_t i=skip;i<c.size();++i) {
        if(!sign(c[i])) continue;
        const auto degree=static_cast<unsigned long>(i-skip);
        if(mpz_cmp_ui(k.v,degree)<0) break;
        budget.charge(1+degree);
        if(!degree) { mpz_set(out.v,c[i].v);continue; }
        const auto kb=bits(k);
        if(kb>budget.limits.power_bits/degree) throw Decline{};
        Z binomial;mpz_bin_ui(binomial.v,k.v,degree);
        budget.product(c[i],binomial);
        mpz_addmul(out.v,c[i].v,binomial.v);
        budget.size(bits(out));
    }
    return out;
}

/* The endpoints have opposite strict signs. False position with the Illinois
   correction handles distant roots; regular bisection bounds the worst case. */
template<class Evaluate> Z first_negative(Evaluate&& eval,Z low,Z high,Budget& budget) {
    Z above=eval(low),below=eval(high);mpz_neg(below.v,below.v);
    int side=0;
    std::size_t count=0;
    while(true) {
        Z gap=sub(high,low);
        if(mpz_cmp_ui(gap.v,1)<=0) return high;
        budget.charge();
        const auto lb=bits(low),hb=bits(high);
        Z middle;
        if(hb-lb>1) {
            const auto bit=lb+(hb-lb)/2;
            if(bit>std::numeric_limits<mp_bitcnt_t>::max()) throw Decline{};
            mpz_setbit(middle.v,static_cast<mp_bitcnt_t>(bit));
        } else if(++count%8) {
            Z denominator;mpz_add(denominator.v,above.v,below.v);
            budget.product(gap,above);
            mpz_mul(middle.v,gap.v,above.v);mpz_fdiv_q(middle.v,middle.v,denominator.v);
            mpz_add(middle.v,middle.v,low.v);
        } else {
            mpz_add(middle.v,low.v,high.v);mpz_fdiv_q_2exp(middle.v,middle.v,1);
        }
        if(cmp(middle,low)<=0) middle=next(low);
        if(cmp(middle,high)>=0) middle=prev(high);
        Z tested=eval(middle);
        if(sign(tested)<0) {
            high=std::move(middle);mpz_neg(below.v,tested.v);
            if(side<0) { mpz_fdiv_q_2exp(above.v,above.v,1);if(!sign(above)) mpz_set_ui(above.v,1); }
            side=-1;
        } else {
            low=std::move(middle);above=std::move(tested);
            if(side>0) { mpz_fdiv_q_2exp(below.v,below.v,1);if(!sign(below)) mpz_set_ui(below.v,1); }
            side=1;
        }
    }
}

struct Run { Z first,last;bool positive; };
inline std::vector<Run> runs(const Vector& c,std::size_t skip,const Z& lo,const Z& hi,Budget& budget) {
    budget.charge();
    if(skip+1>=c.size()||cmp(lo,hi)==0) return {{lo,hi,sign(value(c,skip,lo,budget))>=0}};
    std::vector<Run> result;
    Z position=lo;
    const auto emit=[&](Z a,Z b,bool positive) {
        if(cmp(a,position)<0) a=position;
        if(cmp(a,b)>0) return;
        position=next(b);
        if(!result.empty()&&result.back().positive==positive) result.back().last=std::move(b);
        else result.push_back({std::move(a),std::move(b),positive});
    };
    for(const auto& slope:runs(c,skip+1,lo,prev(hi),budget)) {
        const auto& left=cmp(slope.first,position)<0?position:slope.first;
        Z right=next(slope.last);
        if(cmp(left,right)>0) continue;
        const auto first=sign(value(c,skip,left,budget)),last=sign(value(c,skip,right,budget));
        if((slope.positive?first:last)>=0) emit(left,right,true);
        else if((slope.positive?last:first)<=0) emit(left,right,false);
        else {
            const Z cut=first_negative([&](const Z& k){
                Z v=value(c,skip,k,budget);mpz_mul_2exp(v.v,v.v,1);
                if(slope.positive) mpz_neg(v.v,v.v);
                mpz_add_ui(v.v,v.v,1);return v;
            },left,right,budget);
            emit(left,prev(cut),!slope.positive);
            emit(cut,right,slope.positive);
        }
    }
    return result;
}

/* Twice the Newton polynomial is A*k*k + B*k + C. Rounding sqrt(D)
   down moves either numerator by less than one. A concave reader crosses
   at the upper root. A convex reader must still hit the integer lattice. */
inline std::optional<Z> quadratic_nonpositive(const Vector& c,const Z& lo,const Z* upper,Budget& budget) {
    Z a=c[2],b,constant,discriminant,scratch,root,remainder;
    mpz_mul_2exp(b.v,c[1].v,1);mpz_sub(b.v,b.v,a.v);
    mpz_mul_2exp(constant.v,c[0].v,1);
    const bool concave=sign(a)<0;
    if(concave) {
        mpz_neg(a.v,a.v);mpz_neg(b.v,b.v);mpz_neg(constant.v,constant.v);
    } else {
        budget.product(a,lo);mpz_mul(scratch.v,a.v,lo.v);
        mpz_mul_2exp(scratch.v,scratch.v,1);mpz_add(scratch.v,scratch.v,b.v);
        if(sign(scratch)>=0) return {};
    }
    budget.product(b,b);budget.product(a,constant);
    mpz_mul(discriminant.v,b.v,b.v);
    mpz_mul(scratch.v,a.v,constant.v);mpz_mul_2exp(scratch.v,scratch.v,2);
    mpz_sub(discriminant.v,discriminant.v,scratch.v);
    if(sign(discriminant)<0) return {};
    budget.size(bits(discriminant));mpz_sqrtrem(root.v,remainder.v,discriminant.v);
    Z denominator;mpz_mul_2exp(denominator.v,a.v,1);mpz_neg(scratch.v,b.v);
    Z date;
    if(concave) {
        mpz_add(scratch.v,scratch.v,root.v);
        mpz_fdiv_qr(date.v,root.v,scratch.v,denominator.v);
        if(sign(root)||sign(remainder)) mpz_add_ui(date.v,date.v,1);
    } else {
        mpz_sub(scratch.v,scratch.v,root.v);mpz_cdiv_q(date.v,scratch.v,denominator.v);
    }
    if(cmp(date,lo)<=0||(upper&&cmp(date,*upper)>0)) return {};
    if(!concave&&sign(value(c,0,date,budget))>0) return {};
    return date;
}

inline std::optional<Z> first_nonpositive(Vector c,const Z& lo,const Z* upper,Budget& budget) {
    while(!c.empty()&&!sign(c.back())) c.pop_back();
    if(upper&&cmp(lo,*upper)>0) return {};
    if(c.empty()) return lo;
    if(std::all_of(c.begin(),c.end(),[](const Z& x){return sign(x)>=0;})) {
        const auto first=std::find_if(c.begin(),c.end(),[](const Z& x){return sign(x)>0;});
        return mpz_cmp_ui(lo.v,static_cast<unsigned long>(first-c.begin()))>=0?std::nullopt:std::optional<Z>(lo);
    }
    const auto at_lo=value(c,0,lo,budget);
    if(sign(at_lo)<=0) return lo;
    if(std::all_of(c.begin()+1,c.end(),[](const Z& x){return sign(x)>=0;})) return {};
    if(c.size()==2) {
        Z date,slope;mpz_neg(slope.v,c[1].v);mpz_cdiv_q(date.v,c[0].v,slope.v);
        return upper&&cmp(date,*upper)>0?std::nullopt:std::optional<Z>(std::move(date));
    }
    const auto square_limit=budget.limits.power_bits/2;
    if(c.size()==3&&square_limit>=4&&std::max({bits(c[0]),bits(c[1]),bits(c[2])})<=square_limit-4)
        return quadratic_nonpositive(c,lo,upper,budget);
    const auto degree=static_cast<unsigned long>(c.size()-1);
    const bool descending=std::all_of(c.begin()+1,c.end(),[](const Z& x){return sign(x)<=0;});
    Z hi;
    if(descending) {
        /* The leading debit by itself reaches c[0] once
           (k-degree+1)^degree >= degree! * c[0] / |c[degree]|. */
        Z scaled,lead;
        mpz_fac_ui(scaled.v,degree);budget.product(scaled,c[0]);mpz_mul(scaled.v,scaled.v,c[0].v);
        mpz_neg(lead.v,c.back().v);mpz_cdiv_q(scaled.v,scaled.v,lead.v);
        const bool exact=mpz_root(hi.v,scaled.v,degree)!=0;
        mpz_add_ui(hi.v,hi.v,exact?degree-1:degree);
        if(upper&&cmp(*upper,hi)<0) hi=*upper;
        if(cmp(lo,hi)>=0||sign(value(c,0,hi,budget))>0) return {};
        return first_negative([&](const Z& k){
            Z v=value(c,0,k,budget);mpz_mul_2exp(v.v,v.v,1);mpz_sub_ui(v.v,v.v,1);return v;
        },lo,hi,budget);
    }
    if(upper) hi=*upper;
    else {
        Z sum,term,absolute_lead;mpz_abs(absolute_lead.v,c.back().v);
        for(std::size_t i=0;i<degree;++i) { mpz_abs(term.v,c[i].v);mpz_add(sum.v,sum.v,term.v); }
        mpz_fac_ui(term.v,degree);budget.product(sum,term);mpz_mul(sum.v,sum.v,term.v);
        mpz_fdiv_q(hi.v,sum.v,absolute_lead.v);mpz_add_ui(hi.v,hi.v,degree+1);
        if(cmp(hi,lo)<0) hi=lo;
        if(sign(c.back())<0) mpz_add_ui(hi.v,hi.v,1);
    }
    budget.size(bits(hi));budget.cells(c.size(),3*c.size(),bits(hi));
    for(const auto& r:runs(c,0,lo,hi,budget)) {
        if(!r.positive) return r.first;
        if(!sign(value(c,0,r.first,budget))) return r.first;
        if(cmp(r.first,r.last)==0) continue;
        for(const auto& slope:runs(c,1,r.first,prev(r.last),budget)) {
            if(!sign(value(c,0,slope.first,budget))) return slope.first;
            const auto end=next(slope.last);
            if(!slope.positive&&!sign(value(c,0,end,budget))) {
                return first_negative([&](const Z& k){
                    Z v=value(c,0,k,budget);mpz_mul_2exp(v.v,v.v,1);mpz_sub_ui(v.v,v.v,1);return v;
                },slope.first,end,budget);
            }
        }
    }
    return {};
}

struct Jump {
    Z passes;
    Vector values;
    Status status=Status::up_to;
    bool ended=false,has_values=true,polynomial=false;
};
inline Vector image(const Table& vectors,const Vector& weights,Budget& budget) {
    Vector out(vectors[0].size());
    std::size_t memory=footprint(out);
    for(std::size_t j=0;j<weights.size();++j) {
        if(!sign(weights[j])) continue;
        budget.charge(out.size());
        for(std::size_t i=0;i<out.size();++i) {
            const auto before=bits(out[i]);
            budget.product(weights[j],vectors[j][i]);
            mpz_addmul(out[i].v,weights[j].v,vectors[j][i].v);
            const auto after=bits(out[i]);
            budget.size(after);
            if(after>before) memory+=after/8-before/8;
        }
        budget.memory(memory);
    }
    return out;
}
inline std::optional<Jump> polynomial(const std::vector<pid_row>& rows,const Policy& policy,
          unsigned long period,const Table& difference,const Z* remaining,
          std::optional<std::size_t> stop,bool date_only,Budget& budget) {
    const auto degree=static_cast<unsigned long>(difference.size()-1);
    const Z start(degree+1);
    std::optional<Z> exit,guard_bound;
    if(remaining&&!stop) {
        guard_bound.emplace();
        const auto rest=mpz_fdiv_q_ui(guard_bound->v,remaining->v,period);
        mpz_add(guard_bound->v,guard_bound->v,start.v);
        // The final boundary needs its own policy only for a partial block.
        if(!rest) mpz_sub_ui(guard_bound->v,guard_bound->v,1);
    }
    Table active=difference;
    Table stop_coefficients;
    std::size_t biggest=0;
    for(const auto& vector:difference) for(const auto& x:vector) biggest=std::max(biggest,bits(x));
    budget.size(biggest);
    /* Each forced PC changes any one reader by at most one bit. */
    const auto growth=2*policy.size()+1;
    const std::size_t remember=policy.size()>=128?8:0;
    budget.cells(difference.size(),difference[0].size()*3+period+4+remember,biggest+growth);
    /* Each row reads at most two guards and two minimum predicates. Process
       one row across all coefficients to avoid storing a block's readers. */
    std::array<Vector,4> readers;
    std::array<unsigned,4> kinds{};
    for(auto& c:readers) c.resize(active.size());
    Table searched;
    searched.reserve(remember);
    std::size_t oldest=0,index=0;
    Z amount,minimum_difference;
    for(unsigned long pass=0;pass<period;++pass) {
        budget.charge(active.size()*rows.size());
        for(const auto& row:rows) {
            std::size_t count=0;
            const auto code=policy[index++];
            for(std::size_t j=0;j<active.size();++j) {
                count=0;
                force_row(row,code,active[j],amount,minimum_difference,[&](unsigned kind,const Z& x){
                    kinds[count]=kind;readers[count++][j]=x;
                });
            }
            for(std::size_t i=0;i<count;++i) {
                auto& c=readers[i];
                if(kinds[i]==0) { if(!zero(c)) return {};continue; }
                if(kinds[i]==2) mpz_add_ui(c[0].v,c[0].v,1);
                /* Every basis binomial is positive at start and beyond. */
                if(std::all_of(c.begin(),c.end(),[](const Z& x){return sign(x)>=0;})) {
                    if(zero(c)) return {};
                    continue;
                }
                const auto equal=[&](const Vector& saved) {
                    return std::equal(c.begin(),c.end(),saved.begin(),[](const Z& a,const Z& b){return cmp(a,b)==0;});
                };
                /* The search upper bound can only shrink. An identical
                   predicate already checked cannot improve it again. */
                if(std::any_of(searched.begin(),searched.end(),equal)) continue;
                const Z* bound=exit?&*exit:guard_bound?&*guard_bound:nullptr;
                auto date=first_nonpositive(c,start,bound,budget);
                if(date&&(!exit||cmp(*date,*exit)<0)) exit=std::move(date);
                if(exit&&cmp(*exit,start)<=0) return {};
                if(remember) {
                    if(searched.size()<remember) searched.push_back(c);
                    else { searched[oldest]=c;oldest=(oldest+1)%remember; }
                }
            }
        }
        if(stop) {
            auto& c=stop_coefficients.emplace_back();
            for(const auto& vector:active) c.push_back(vector[*stop]);
        }
    }
    const auto state_at=[&](const Z& block,unsigned long rest) {
        Vector weights(difference.size());
        budget.size(bits(block));
        for(std::size_t i=0;i<weights.size();++i) {
            if(i&&bits(block)>budget.limits.power_bits/i) throw Decline{};
            budget.charge(i+1);mpz_bin_ui(weights[i].v,block.v,static_cast<unsigned long>(i));
        }
        auto state=image(difference,weights,budget);
        for(unsigned long q=0;q<rest;++q) force_pass(rows,policy,q*rows.size(),state,Ignore{},budget);
        return state;
    };
    std::optional<Z> best;
    unsigned long offset=0;
    const auto last_valid=exit?std::optional<Z>(prev(*exit)):std::nullopt;
    for(unsigned long i=0;i<stop_coefficients.size();++i) {
        auto date=first_nonpositive(std::move(stop_coefficients[i]),start,best?&*best:(last_valid?&*last_valid:nullptr),budget);
        if(date&&(!best||cmp(*date,*best)<0)) { best=std::move(date);offset=i+1; }
    }
    Jump out;out.polynomial=true;
    if(best) {
        out.passes=sub(*best,start);mpz_mul_ui(out.passes.v,out.passes.v,period);mpz_add_ui(out.passes.v,out.passes.v,offset);
        if(!remaining||cmp(out.passes,*remaining)<=0) {
            out.ended=true;out.status=Status::found;out.has_values=!date_only;
            if(out.has_values) out.values=state_at(*best,offset);
            return out;
        }
    } else if(!exit&&stop) {
        out.ended=true;out.status=Status::never;
        if(!remaining||date_only) { out.has_values=false;return out; }
    }
    Z hi;
    unsigned long rest=0;
    if(remaining) {
        rest=mpz_fdiv_q_ui(hi.v,remaining->v,period);
        mpz_add(hi.v,hi.v,start.v);
    }
    if(!exit||(remaining&&(cmp(*exit,hi)>0||(cmp(*exit,hi)==0&&!rest)))) {
        if(!remaining) return {};
        out.passes=*remaining;out.ended=true;out.has_values=!date_only;
        if(out.has_values) out.values=state_at(hi,rest);
        return out;
    }
    out.passes=sub(*exit,start);mpz_mul_ui(out.passes.v,out.passes.v,period);
    out.values=state_at(*exit,0);
    return out;
}

/* The chronological independent Krylov vectors span an invariant cyclic
   subspace. Its monic minimal polynomial divides the integer characteristic
   polynomial, so an integral witness suffices. Eliminate without fractions. */
inline std::optional<Vector> relation(const Table& vectors,Budget& budget) {
    const auto order=vectors.size()-1,width=vectors[0].size();
    if(order==1) {
        const auto& a=vectors[0];const auto& b=vectors[1];
        Vector result(1);
        std::size_t pivot=0;
        while(pivot<width&&!sign(a[pivot])) ++pivot;
        if(pivot==width||!mpz_divisible_p(b[pivot].v,a[pivot].v)) return {};
        mpz_divexact(result[0].v,b[pivot].v,a[pivot].v);
        if(sign(result[0])<0) return {};
        budget.charge(width);
        Z check;
        for(std::size_t i=0;i<width;++i) {
            budget.product(result[0],a[i]);mpz_mul(check.v,result[0].v,a[i].v);
            if(cmp(check,b[i])) return {};
        }
        return result;
    }
    /* Stream coordinate equations through the pivot rows. An inconsistent
       coordinate can rule out a relation before visiting the remaining ones. */
    Table basis(order);
    Vector equation(order+1);
    std::size_t memory=0,bytes=footprint(equation);
    for(std::size_t i=0;i<width;++i) {
        budget.charge(order+1);
        for(std::size_t j=0;j<=order;++j) {
            const auto before=bits(equation[j]),after=bits(vectors[j][i]);
            if(after>before) bytes+=after/8-before/8;
            equation[j]=vectors[j][i];
        }
        budget.memory(memory+bytes);
        for(std::size_t j=0;j<order;++j) if(sign(equation[j])) {
            auto& row=basis[j];
            if(row.empty()) {
                row.swap(equation);equation.resize(order+1);memory+=bytes;bytes=footprint(equation);
                break;
            }
            budget.charge(order-j+1);
            Z gcd,left,right,common;
            mpz_gcd(gcd.v,row[j].v,equation[j].v);
            mpz_divexact(left.v,row[j].v,gcd.v);mpz_divexact(right.v,equation[j].v,gcd.v);
            for(std::size_t k=j+1;k<=order;++k) {
                const auto before=bits(equation[k]);
                budget.product(left,equation[k]);budget.product(right,row[k]);
                mpz_mul(equation[k].v,equation[k].v,left.v);mpz_submul(equation[k].v,row[k].v,right.v);
                const auto after=bits(equation[k]);
                budget.size(after);
                if(after>before) bytes+=after/8-before/8;
                budget.memory(memory+bytes);
                if(mpz_cmp_ui(common.v,1)!=0) mpz_gcd(common.v,common.v,equation[k].v);
            }
            mpz_set_ui(equation[j].v,0);
            /* GMP retains previously allocated limbs when coefficients shrink. */
            if(mpz_cmp_ui(common.v,1)>0)
                for(std::size_t k=j+1;k<=order;++k) mpz_divexact(equation[k].v,equation[k].v,common.v);
        }
        if(sign(equation.back())) return {};
    }
    Vector result(order);
    for(std::size_t i=order;i>0;--i) {
        const auto j=i-1;
        const auto& row=basis[j];
        if(row.empty()) continue;
        Z rhs=row.back();
        for(std::size_t k=j+1;k<order;++k) if(sign(result[k])) {
            budget.product(row[k],result[k]);mpz_submul(rhs.v,row[k].v,result[k].v);
        }
        if(sign(rhs)*sign(row[j])<0||!mpz_divisible_p(rhs.v,row[j].v)) return {};
        mpz_divexact(result[j].v,rhs.v,row[j].v);
    }
    return result;
}

inline Vector multiply(const Vector& x,const Table& matrix,Budget& budget) {
    Vector out(x.size());
    for(std::size_t i=0;i<x.size();++i) if(sign(x[i])) {
        budget.charge(x.size());
        for(std::size_t j=0;j<x.size();++j) if(sign(matrix[i][j])) {
            budget.product(x[i],matrix[i][j]);
            mpz_addmul(out[j].v,x[i].v,matrix[i][j].v);budget.size(bits(out[j]));
        }
    }
    return out;
}
inline Vector coordinates(const Vector& relation,unsigned shift,Z count,Budget& budget) {
    const auto order=relation.size();
    Vector row(order);
    if(!shift&&mpz_cmp_ui(relation[0].v,1)==0&&
       std::all_of(relation.begin()+1,relation.end(),[](const Z& x){return !sign(x);})) {
        mpz_set_ui(row[mpz_fdiv_ui(count.v,static_cast<unsigned long>(order))].v,1);return row;
    }
    const auto path=order*order;
    /* A nonpermutation companion can branch within a return path. Avoid
       squaring it at all when the requested exponent is beyond this budget. */
    const auto power_bits=budget.limits.power_bits;
    const auto native_max=std::numeric_limits<unsigned long>::max()/path;
    if(native_max>=2&&power_bits<=native_max-2){
        if(mpz_cmp_ui(count.v,static_cast<unsigned long>(path*(power_bits+2)))>0)throw Decline{};
    }else{
        // Production admits companion order up to 16, so path fits GMP's ui.
        Z threshold;
        mpz_import(threshold.v,1,1,sizeof power_bits,0,0,&power_bits);
        mpz_add_ui(threshold.v,threshold.v,2);
        mpz_mul_ui(threshold.v,threshold.v,static_cast<unsigned long>(path));
        if(mpz_cmp(count.v,threshold.v)>0)throw Decline{};
    }
    Table matrix(order,Vector(order));
    for(std::size_t i=0;i<order;++i) {
        if(shift) mpz_set_ui(matrix[i][i].v,1);
        if(i+1<order) mpz_set_ui(matrix[i][i+1].v,1);
    }
    for(std::size_t j=0;j<order;++j) mpz_add(matrix.back()[j].v,matrix.back()[j].v,relation[j].v);
    mpz_set_ui(row[0].v,1);
    while(sign(count)) {
        budget.charge();
        if(mpz_odd_p(count.v)) { row=multiply(row,matrix,budget);budget.memory(footprint(row)); }
        mpz_fdiv_q_2exp(count.v,count.v,1);
        if(sign(count)) {
            Table square; square.reserve(order);
            std::size_t memory=0;
            for(const auto& m:matrix) {
                square.push_back(multiply(m,matrix,budget));
                memory+=footprint(square.back());budget.memory(memory);
            }
            matrix=std::move(square);
        }
    }
    return row;
}
inline std::optional<Jump> permanent(const std::vector<pid_row>& rows,const Policy& policy,
          unsigned long period,const Table& vectors,const Vector& coefficients,unsigned shift,
          const Z* remaining,std::optional<std::size_t> stop,bool date_only,Budget& budget) {
    const auto order=coefficients.size();
    for(std::size_t i=0;i<order;++i) {
        Vector state=vectors[i];
        if(std::any_of(state.begin(),state.end(),[](const Z& x){return sign(x)<0;})) return {};
        for(unsigned long p=0;p<period;++p) {
            bool valid=true;
            force_pass(rows,policy,p*rows.size(),state,[&](unsigned kind,const Z& x){
                const int s=sign(x);
                if((kind==0&&s)||(kind!=0&&s<0)||(!shift&&kind==1&&!s)) valid=false;
            },budget);
            if(!valid||(stop&&sign(state[*stop])<((!shift||!i)?1:0))) return {};
        }
    }
    Jump out;out.ended=true;
    if(stop) {
        out.status=Status::never;
        if(!remaining||date_only) { out.has_values=false;return out; }
    }
    if(!remaining) return {};
    Z count;
    const auto rest=mpz_fdiv_q_ui(count.v,remaining->v,period);
    mpz_add_ui(count.v,count.v,static_cast<unsigned long>(order));
    budget.size(bits(count));
    const auto weights=coordinates(coefficients,shift,std::move(count),budget);
    out.values=image(vectors,weights,budget);out.passes=*remaining;
    for(unsigned long p=0;p<rest;++p) force_pass(rows,policy,p*rows.size(),out.values,Ignore{},budget);
    return out;
}

inline std::optional<Jump> attempt(const std::vector<pid_row>& rows,const std::deque<Policy>& policies,
          const std::deque<Vector>& states,unsigned long period,std::size_t blocks,const Z* remaining,
          std::optional<std::size_t> stop,bool date_only,Budget& budget) {
    const auto n=states.back().size();
    std::size_t biggest=0;
    for(std::size_t j=0;j<=blocks;++j)
        for(const auto& x:states[states.size()-1-j*period]) biggest=std::max(biggest,bits(x));
    budget.size(biggest);budget.cells(4*(blocks+1),n,biggest+blocks);
    Policy policy;policy.reserve(period*rows.size());
    for(std::size_t i=policies.size()-period;i<policies.size();++i)
        policy.insert(policy.end(),policies[i].begin(),policies[i].end());
    Table difference{states.back()};
    for(std::size_t order=1;order<=blocks;++order) {
        const auto& start=states[states.size()-1-order*period];
        Table previous=std::move(difference);difference.clear();difference.reserve(order+1);difference.push_back(start);
        budget.charge(order*n);
        for(const auto& old:previous) {
            auto& next_diff=difference.emplace_back(n);
            const auto& earlier=difference[difference.size()-2];
            for(std::size_t i=0;i<n;++i) mpz_sub(next_diff[i].v,old[i].v,earlier[i].v);
        }
        if(zero(difference.back())) {
            if(remaining&&mpz_cmp_ui(remaining->v,period)<0) return {};
            difference.pop_back();return polynomial(rows,policy,period,difference,remaining,stop,date_only,budget);
        }
        bool nonnegative=true;
        for(const auto& vector:difference)
            if(std::any_of(vector.begin(),vector.end(),[](const Z& x){return sign(x)<0;})) { nonnegative=false;break; }
        if(nonnegative) {
            const auto r=relation(difference,budget);
            if(r) if(auto jump=permanent(rows,policy,period,difference,*r,1,remaining,stop,date_only,budget)) return jump;
        }
        /* A permanent boundary recurrence must include its first generator
           with a positive integral coefficient. Its other terms are
           nonnegative, so a decreasing coordinate rules it out. */
        budget.charge(n);
        bool dominates=true;
        for(std::size_t i=0;i<n;++i) if(cmp(start[i],states.back()[i])>0) { dominates=false;break; }
        if(!dominates) continue;
        Table base;base.reserve(order+1);
        for(std::size_t j=order+1;j>0;--j) base.push_back(states[states.size()-1-(j-1)*period]);
        const auto r=relation(base,budget);
        if(r&&sign(r->front())) if(auto jump=permanent(rows,policy,period,base,*r,0,remaining,stop,date_only,budget)) return jump;
    }
    return {};
}

struct Projection {
    std::vector<std::size_t> consumed,flags,outside;
    Projection(const std::vector<pid_row>& rows,std::size_t width) {
        std::vector<unsigned char> roles(width);
        for(const auto& row:rows) for(unsigned k=0;k<3;++k)
            for(unsigned j=0;j<row.size[k];++j) roles[row.variable[k][j]]|=static_cast<unsigned char>(1u<<k);
        for(std::size_t v=0;v<width;++v) {
            if(roles[v]&1) consumed.push_back(v);
            else {
                if(roles[v]&2) flags.push_back(v);
                if(roles[v]&4) outside.push_back(v);
            }
        }
    }
    struct Mark { Vector core,output;std::vector<bool> guards;Z step; };
    bool same(const Mark& key,const Vector& x,Budget& budget) const {
        budget.charge(1+(consumed.size()+flags.size())/8);
        for(std::size_t i=0;i<consumed.size();++i) if(cmp(key.core[i],x[consumed[i]])) return false;
        for(std::size_t i=0;i<flags.size();++i) if(key.guards[i]!=(sign(x[flags[i]])>0)) return false;
        return true;
    }
    std::optional<Z> scale(const Mark& key,const Vector& x,Budget& budget) const {
        budget.charge(1+(consumed.size()+flags.size())/8);
        for(std::size_t i=0;i<flags.size();++i) if(key.guards[i]!=(sign(x[flags[i]])>0)) return {};
        Z factor,check;
        for(std::size_t i=0;i<consumed.size();++i) {
            const auto& a=key.core[i];const auto& b=x[consumed[i]];
            if(!sign(a)) { if(sign(b)) return {};continue; }
            if(cmp(a,b)>=0) return {};
            if(!sign(factor)) {
                mpz_tdiv_qr(factor.v,check.v,b.v,a.v);
                if(sign(check)||mpz_cmp_ui(factor.v,2)<0) return {};
            } else {
                if(bits(a)+bits(factor)-1>bits(b)) return {};
                budget.product(a,factor);mpz_mul(check.v,a.v,factor.v);
                if(cmp(check,b)) return {};
            }
        }
        if(!sign(factor)) return {};
        return factor;
    }
    Mark mark(const Vector& x,const Z& step) const {
        Mark key;key.core.reserve(consumed.size());key.output.reserve(outside.size());key.guards.reserve(flags.size());key.step=step;
        for(auto i:consumed) key.core.push_back(x[i]);
        for(auto i:outside) key.output.push_back(x[i]);
        for(auto i:flags) key.guards.push_back(sign(x[i])>0);
        return key;
    }
};
inline std::size_t bounded_values(const Vector& x,Budget& budget) {
    std::size_t memory=x.size()*(sizeof(Z)+sizeof(mp_limb_t));
    for(const auto& a:x) {
        const auto size=bits(a);budget.size(size);memory+=size/8;
    }
    return memory;
}

inline bool extend_trace(const std::vector<std::size_t>& run,const std::vector<std::size_t>& wanted,
                         std::size_t order) {
    // Require three matching blocks and a longer period with an untried order.
    for(std::size_t p=6;p<run.size();++p) {
        if(run[p]<2*p||wanted[p]>order) continue;
        bool shorter=false;
        for(std::size_t q=1;q<=p/2&&!shorter;++q) shorter=p%q==0&&run[q]>=run[p];
        if(!shorter) return true;
    }
    return false;
}

} // namespace detail

/* L0 rows and their local coordinates have been validated by the caller.
   An incomplete outcome is always at a real original-pass boundary. */
inline Outcome advance(const std::vector<pid_row>& rows,const Vector& values,mpz_srcptr horizon,
                std::optional<std::size_t> stop,bool date_only,const Limits& limits={}) {
    using namespace detail;
    if(!horizon&&!stop) throw std::invalid_argument("unbounded phase advance requires a stop coordinate");
    Outcome out;out.values=values;
    auto& x=out.values;
    auto& t=out.steps;
    const auto finish=[&](Status status,bool keep) {
        out.status=status;out.complete=true;out.has_values=keep;
        if(!keep) x.clear();
    };
    if(stop&&!sign(x[*stop])) { finish(Status::found,!date_only);return out; }
    if(horizon&&!mpz_sgn(horizon)) { finish(Status::up_to,!date_only);return out; }
    if(rows.empty()) {
        if(horizon&&(!stop||!date_only)) mpz_set(t.v,horizon);
        finish(stop?Status::never:Status::up_to,!date_only&&horizon);return out;
    }
    Budget budget{limits,limits.work};
    const auto idle=std::min<std::size_t>(limits.idle,32);
    const auto max_period=std::min(limits.max_period,idle/2);
    const auto max_degree=std::min<std::size_t>(limits.max_degree,16);
    const auto keep=(max_degree+2)*max_period+2;
    const auto arena=limits.temp_bytes/4;
    const bool long_trace=!horizon||mpz_cmp_ui(horizon,4096)>=0;
    const bool ray_probe=idle==32&&rows.size()<=64&&(!horizon||mpz_cmp_ui(horizon,16384)>=0);
    const auto ray_hint=ray_probe&&limits.ray_prefix<=4&&limits.ray_period&&limits.ray_period<=64?
        std::min(64u,limits.ray_prefix+limits.ray_period):0;
    try {
        budget.charge(values.size());budget.charge(rows.size());
        auto bytes=bounded_values(x,budget);
        if(bytes>arena||rows.size()>arena-bytes) return out;
        Projection projection(rows,x.size());
        std::vector<Projection::Mark> prefix_seen,seen;
        std::size_t prefix_memory=0,seen_memory=0;
        const auto mark=[&](std::vector<Projection::Mark>& marks,std::size_t& memory) {
            const auto need=bytes+sizeof(Projection::Mark)+x.size()/8+bits(t)/8;
            if(marks.size()>=64||need>arena/2-memory) return;
            memory+=need;marks.push_back(projection.mark(x,t));
        };
        mark(prefix_seen,prefix_memory);
        if(!limits.ray_only) mark(seen,seen_memory);
        const auto cycle=[&](const Projection::Mark& previous,const Z* factor=nullptr) {
            if(mpz_cmp_ui(t.v,64)<=0&&mpz_cmp_ui(previous.step.v,4)<=0) {
                const auto from=static_cast<unsigned>(mpz_get_ui(previous.step.v));
                const auto length=static_cast<unsigned>(mpz_get_ui(t.v))-from;
                if(factor||length>4) { out.ray_prefix=from;out.ray_period=length; }
            }
            if(stop&&(date_only||!horizon)) { ++out.cycles;finish(Status::never,false);return; }
            Z period=sub(t,previous.step),remaining,repeats,skipped;
            mpz_sub(remaining.v,horizon,t.v);
            if(date_only) {
                mpz_add(out.jumped_passes.v,out.jumped_passes.v,remaining.v);mpz_set(t.v,horizon);
                ++out.cycles;finish(Status::up_to,false);return;
            }
            mpz_fdiv_q(repeats.v,remaining.v,period.v);
            if(sign(repeats)) {
                Vector state=x;
                Z accumulation=repeats;
                if(factor) {
                    const auto exponent_bits=bits(*factor);
                    if(!mpz_fits_ulong_p(repeats.v)||mpz_get_ui(repeats.v)>limits.power_bits/exponent_bits) throw Decline{};
                    const auto exponent=mpz_get_ui(repeats.v);
                    const auto power_bits=exponent*exponent_bits;
                    budget.memory(1+power_bits/8);budget.charge(1+power_bits/256);
                    Z power;mpz_pow_ui(power.v,factor->v,exponent);
                    if(!projection.outside.empty()) {
                        const auto divisor=prev(*factor);accumulation=prev(power);
                        mpz_divexact(accumulation.v,accumulation.v,divisor.v);
                        /* The observed increment belongs to the preceding
                           period. The next period starts at factor times it. */
                        budget.product(accumulation,*factor);mpz_mul(accumulation.v,accumulation.v,factor->v);
                    }
                    for(auto v:projection.consumed) {
                        budget.product(state[v],power);mpz_mul(state[v].v,state[v].v,power.v);
                        budget.size(bits(state[v]));
                    }
                }
                for(std::size_t i=0;i<projection.outside.size();++i) {
                    auto& amount=state[projection.outside[i]];
                    const auto drift=sub(amount,previous.output[i]);
                    budget.product(accumulation,drift);mpz_addmul(amount.v,accumulation.v,drift.v);
                    budget.size(bits(amount));
                }
                budget.memory(footprint(state));
                mpz_mul(skipped.v,repeats.v,period.v);x=std::move(state);
                mpz_add(t.v,t.v,skipped.v);mpz_add(out.jumped_passes.v,out.jumped_passes.v,skipped.v);
            }
            ++out.cycles;
            if(stop) out.status=Status::never;
        };
        std::deque<Policy> policies;
        std::deque<Vector> states{x};
        std::deque<std::size_t> state_memory{bytes};
        std::size_t trace_memory=state_memory.front();
        std::vector<std::size_t> run(max_period+1),wanted(max_period+1,2);
        std::size_t since=0;
        while(!horizon||mpz_cmp(t.v,horizon)<0) {
            const bool look_ray=ray_probe&&idle&&out.jumps==0&&since<64&&!prefix_seen.empty();
            const bool extend=idle==32&&since>=idle&&since<64&&long_trace&&extend_trace(run,wanted,max_degree+1);
            if(!look_ray&&(limits.ray_only||(since>=idle&&!extend))) return out;
            budget.charge(rows.size());budget.charge(x.size());
            Policy policy;
            if(!limits.ray_only) policy.reserve(rows.size());
            literal(rows,x,limits.ray_only?nullptr:&policy);
            mpz_add_ui(t.v,t.v,1);++out.literal_passes;++since;
            if(stop&&!sign(x[*stop])) { finish(Status::found,!date_only);return out; }
            if(horizon&&mpz_cmp(t.v,horizon)==0) break;
            bytes=bounded_values(x,budget);
            if(bytes>arena||policy.size()>arena-bytes) return out;
            const bool prefix=mpz_cmp_ui(t.v,4)<=0;
            const bool check_ray=look_ray&&(!ray_hint||since>=ray_hint);
            if(prefix||check_ray) {
                auto previous=std::find_if(prefix_seen.begin(),prefix_seen.end(),[&](const auto& a){return projection.same(a,x,budget);});
                std::optional<Z> factor;
                if(check_ray&&previous==prefix_seen.end()) {
                    for(auto candidate=prefix_seen.begin();candidate!=prefix_seen.end();++candidate) {
                        factor=projection.scale(*candidate,x,budget);
                        if(factor) { previous=candidate;break; }
                    }
                }
                if(previous!=prefix_seen.end()) {
                    cycle(*previous,factor?&*factor:nullptr);
                    if(out.complete) return out;
                    if(horizon&&mpz_cmp(t.v,horizon)==0) break;
                    /* The remaining suffix is shorter than an observed cycle. */
                    while(mpz_cmp(t.v,horizon)<0) {
                        budget.charge(rows.size());literal(rows,x);
                        mpz_add_ui(t.v,t.v,1);++out.literal_passes;
                    }
                    break;
                }
                if(prefix) mark(prefix_seen,prefix_memory);
            } else if(!look_ray&&!prefix_seen.empty()) { prefix_seen.clear();prefix_memory=0; }
            if(limits.ray_only) continue;
            if(since>idle&&!extend&&!(look_ray&&ray_hint&&since<=ray_hint)) continue;
            const auto old_size=policies.size();
            for(std::size_t p=1;p<=std::min(old_size,max_period);++p) {
                if(policy==policies[old_size-p]) ++run[p];
                else { run[p]=0;wanted[p]=2; }
            }
            while(!policies.empty()&&(policies.size()>=keep||bytes+policy.size()>arena-trace_memory)) {
                trace_memory-=policies.front().size()+state_memory.front();
                policies.pop_front();states.pop_front();state_memory.pop_front();
            }
            if(bytes+policy.size()>arena-trace_memory) return out;
            trace_memory+=bytes+policy.size();
            policies.push_back(std::move(policy));states.push_back(x);state_memory.push_back(bytes);
            // First try short recurrences as usual. The old observation only
            // delays later attempts until its proposed boundary is tested.
            if(look_ray&&since>8&&since<ray_hint) continue;
            const auto known=policies.size();
            for(std::size_t p=1;p<=std::min(known/2,max_period);++p) {
                const auto blocks=(run[p]+p)/p;
                if(run[p]%p||blocks<wanted[p]) continue;
                const auto observed=std::min({blocks,max_degree+1,known/p});
                if(observed<2) continue;
                Z remaining;
                if(horizon) mpz_sub(remaining.v,horizon,t.v);
                auto jump=attempt(rows,policies,states,static_cast<unsigned long>(p),observed,
                                  horizon?&remaining:nullptr,stop,date_only,budget);
                if(!jump) { wanted[p]=blocks+std::max<std::size_t>(1,blocks/2);break; }
                if(jump->has_values) bytes=bounded_values(jump->values,budget);
                mpz_add(t.v,t.v,jump->passes.v);mpz_add(out.jumped_passes.v,out.jumped_passes.v,jump->passes.v);
                ++out.jumps;
                if(jump->polynomial) ++out.polynomial; else ++out.permanent;
                if(jump->has_values) x=std::move(jump->values);
                if(jump->ended) {
                    finish(jump->status==Status::up_to?out.status:jump->status,jump->has_values);return out;
                }
                auto previous=std::find_if(seen.begin(),seen.end(),[&](const auto& a){return projection.same(a,x,budget);});
                if(previous!=seen.end()) {
                    cycle(*previous);
                    if(out.complete) return out;
                    if(horizon&&mpz_cmp(t.v,horizon)==0) break;
                    bytes=footprint(x);
                    seen.clear();seen_memory=0;
                } else if(out.jumps>=limits.max_jumps) return out;
                else mark(seen,seen_memory);
                policies.clear();states.clear();states.push_back(x);
                if(bytes>arena||rows.size()>arena-bytes) return out;
                state_memory.clear();state_memory.push_back(bytes);trace_memory=state_memory.front();
                std::fill(run.begin(),run.end(),0);std::fill(wanted.begin(),wanted.end(),2);
                since=0;
                break;
            }
        }
        finish(out.status,!date_only);
    } catch(const Decline&) {
        /* A proof builds candidate state before committing elapsed passes. */
    }
    return out;
}

} // namespace d0::l0_dynamic
#endif
