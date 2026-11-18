#ifndef PID_HIERARCHY_PAYMENTS_HPP
#define PID_HIERARCHY_PAYMENTS_HPP

#include "d0.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <array>
#include <limits>

namespace d0::hierarchy_payments {

using Mask=std::uint32_t;
constexpr std::size_t max_width=16,max_rows=96,max_calls=8;
constexpr unsigned root_phases=32,child_phases=64,max_work=8192,min_expansion=256;
static_assert(root_phases<=std::numeric_limits<std::uint8_t>::max());
constexpr unsigned long clock_bits=256,matrix_bits=4096;
constexpr std::size_t cache_bytes=64u<<10,cache_groups=16;
constexpr Mask bit(std::size_t v){return Mask{1}<<v;}
inline bool empty(const Z& x){return !mpz_sgn(x.v);}
inline bool fits_word(mpz_srcptr value){
    if constexpr(GMP_NUMB_BITS==64)return mpz_size(value)<=1;
    else if constexpr(GMP_NUMB_BITS==32)return mpz_size(value)<=2;
    else return mpz_sizeinbase(value,2)<=64;
}

struct Declined {};

inline Mask mask(const Vector& state){
    Mask result=0;
    for(std::size_t v=0;v<state.size();++v)if(!empty(state[v]))result|=bit(v);
    return result;
}

inline Mask bits(const pid_row& row,unsigned role){
    Mask result=0;
    for(unsigned i=0;i<row.size[role];++i)result|=bit(row.variable[role][i]);
    return result;
}

struct Point {
    Mask support=0;
    Vector control;

    bool operator==(const Point& other)const{
        return support==other.support&&std::equal(control.begin(),control.end(),other.control.begin(),
            [](const Z& a,const Z& b){return mpz_cmp(a.v,b.v)==0;});
    }
};

struct Cone {
    std::array<std::size_t,max_width> slots;
    std::vector<std::size_t> coordinates;

    Point project(const Vector& state)const{
        Point result{mask(state),{}};
        result.control.reserve(coordinates.size());
        for(auto v:coordinates)result.control.push_back(state[v]);
        return result;
    }
};

template<class Events>
std::optional<Cone> project(const Events& events,std::size_t width,std::size_t calls){
    if(!calls||calls>max_calls||width>max_width)return std::nullopt;
    Mask exact=0;
    std::size_t rows=0;
    bool nested=false;
    for(const auto& event:events){
        if(event.kind==2)nested=false;
        else if(event.kind==1){
            if(nested)return std::nullopt;
            nested=true;
            exact|=bits(event.row,0);
        }else if(event.row.size[0]!=1||++rows>max_rows)return std::nullopt;
    }
    for(;;){
        const auto previous=exact;
        for(const auto& event:events)if(!event.kind&&(bits(event.row,2)&exact))
            exact|=bits(event.row,0);
        if(exact==previous)break;
    }
    Cone result;
    result.slots.fill(max_width);
    for(std::size_t v=0;v<width;++v)if(exact&bit(v)){
        result.slots[v]=result.coordinates.size();
        result.coordinates.push_back(v);
    }
    return result;
}

struct Payment {
    std::size_t pc=0,repeat=0;
    std::vector<Mask> visits;
    Z paid,residual;
};
struct Calendar {
    Point key;
    std::vector<Mask> masks;
    std::vector<std::vector<Payment>> phases;
    std::uint8_t repeat=0,first_wide_phase=root_phases;

    bool cyclic()const{return repeat<phases.size();}
    bool requires_gmp(mpz_srcptr steps)const{
        return first_wide_phase<root_phases&&mpz_cmp_ui(steps,first_wide_phase)>0;
    }
};

inline void add_control(Z& dst,const Z& amount){
    mpz_add(dst.v,dst.v,amount.v);
    if(mpz_sizeinbase(dst.v,2)>clock_bits)throw Declined{};
}

template<class Events> class Walk {
    const Events& events;
    const std::vector<std::size_t>& next;
    const Cone& cone;
    std::array<Mask,max_rows+2*max_calls> required,targets;
    unsigned work=max_work,expanded=0;

    void row(std::size_t pc,Point& state){
        if(!work)throw Declined{};
        --work;
        if((state.support&required[pc])!=required[pc])return;
        const auto& word=events[pc].row;
        const auto source=word.variable[0][0];
        state.support=(state.support^bit(source))|targets[pc];
        const auto slot=cone.slots[source];
        if(slot==max_width)return;
        auto& value=state.control[slot];
        for(unsigned j=0;j<word.size[2];++j){
            const auto target=cone.slots[word.variable[2][j]];
            if(target!=max_width)add_control(state.control[target],value);
        }
        mpz_set_ui(value.v,0);
    }

    Payment child(std::size_t pc,std::size_t end,const Z& timer,Point& state){
        Payment result;
        result.pc=pc;
        const auto guard=bits(events[pc].row,1);
        std::vector<Point> seen;
        for(unsigned paid=0;;++paid){
            if(mpz_cmp_ui(timer.v,paid)==0){
                result.repeat=paid;
                result.paid=timer;
                return result;
            }
            if(guard&&!(state.support&guard)){
                result.repeat=paid;
                mpz_set_ui(result.paid.v,paid);
                mpz_sub_ui(result.residual.v,timer.v,paid);
                return result;
            }
            const auto hit=std::find(seen.begin(),seen.end(),state);
            if(hit!=seen.end()){
                result.repeat=static_cast<std::size_t>(hit-seen.begin());
                const auto prefix=static_cast<unsigned long>(result.repeat);
                const auto period=paid-prefix;
                const auto index=(mpz_fdiv_ui(timer.v,period)+period-prefix%period)%period;
                state=seen[result.repeat+index];
                result.paid=timer;
                return result;
            }
            if(paid==child_phases)throw Declined{};
            seen.push_back(state);
            result.visits.push_back(state.support);
            for(auto i=pc+1;i<end;++i)row(i,state);
        }
    }

    std::vector<Payment> pass(Point& state,Calendar& calendar){
        std::vector<Payment> paid;
        for(std::size_t pc=0;pc<events.size();){
            const auto& event=events[pc];
            if(!event.kind){row(pc++,state);continue;}
            const auto end=next[pc]-1;
            if((state.support&required[pc])==required[pc]){
                const auto timer=event.row.variable[0][0];
                const auto slot=cone.slots[timer];
                const auto available=state.control[slot];
                auto paid_call=child(pc,end,available,state);
                // Only constants written by settlement force the whole phase to use GMP.
                if(calendar.first_wide_phase==root_phases&&!fits_word(available.v)&&
                        (!fits_word(paid_call.residual.v)||(event.row.size[2]&&!fits_word(paid_call.paid.v))))
                    calendar.first_wide_phase=static_cast<std::uint8_t>(calendar.phases.size());
                const auto count=static_cast<unsigned long>(end-pc-1);
                if(count&&expanded<=min_expansion){
                    const auto room=(min_expansion-expanded)/count;
                    if(mpz_cmp_ui(paid_call.paid.v,room)>0)expanded=min_expansion+1;
                    else expanded+=static_cast<unsigned>(count*mpz_get_ui(paid_call.paid.v));
                }
                state.control[slot]=paid_call.residual;
                if(empty(paid_call.residual))state.support^=bit(timer);
                if(event.row.size[2]){
                    const auto counter=event.row.variable[2][0];
                    state.support|=bit(counter);
                    const auto target=cone.slots[counter];
                    if(target!=max_width)add_control(state.control[target],paid_call.paid);
                }
                paid.push_back(std::move(paid_call));
            }
            pc=end+1;
        }
        return paid;
    }

public:
    Walk(const Events& code,const std::vector<std::size_t>& after,const Cone& projection)
        :events(code),next(after),cone(projection){
        for(std::size_t i=0;i<events.size();++i)if(events[i].kind!=2){
            required[i]=bits(events[i].row,0)|bits(events[i].row,1);
            targets[i]=bits(events[i].row,2);
        }
    }

    Calendar schedule(Point start,Mask observer){
        for(const auto& value:start.control)if(mpz_sizeinbase(value.v,2)>clock_bits)throw Declined{};
        auto state=start;
        Calendar result;
        result.key=std::move(start);
        std::vector<Point> seen;
        for(unsigned elapsed=0;elapsed<=root_phases;++elapsed){
            if(observer&&!(state.support&observer)){
                if(expanded<=min_expansion)break;
                result.masks.push_back(state.support);
                result.repeat=static_cast<std::uint8_t>(result.phases.size());
                return result;
            }
            const auto hit=std::find(seen.begin(),seen.end(),state);
            if(hit!=seen.end()&&expanded>min_expansion){
                result.repeat=static_cast<std::uint8_t>(hit-seen.begin());
                return result;
            }
            if(elapsed==root_phases||hit!=seen.end())break;
            seen.push_back(state);
            result.masks.push_back(state.support);
            result.phases.push_back(pass(state,result));
        }
        throw Declined{};
    }
};

struct Operator {Matrix transform; Vector peak;};
struct Prepared {Z steps; Operator matrix;};
struct Variant {
    Calendar calendar;
    std::array<std::unique_ptr<Prepared>,2> prepared;
};
struct Cache {
    Cone cone;
    std::array<std::unique_ptr<Variant>,2> variants;
};

inline Operator identity(std::size_t width,Mask active){
    Operator output;
    output.transform.n=width;
    output.transform.a.resize(width*width);
    output.peak.resize(width);
    for(std::size_t v=0;v<width;++v)if(active&bit(v)){
        mpz_set_ui(output.transform.a[v*width+v].v,1);
        mpz_set_ui(output.peak[v].v,1);
    }
    return output;
}

inline bool equal(const Vector& a,const Vector& b){
    return std::equal(a.begin(),a.end(),b.begin(),b.end(),
        [](const Z& x,const Z& y){return mpz_cmp(x.v,y.v)==0;});
}

inline void peak(Operator& op){
    const auto width=op.transform.n;
    Z mass;
    for(std::size_t j=0;j<width;++j){
        mpz_set_ui(mass.v,0);
        for(std::size_t i=0;i<width;++i)
            numeric_limit::add(mass.v,mass.v,op.transform.a[i*width+j].v);
        if(mpz_cmp(mass.v,op.peak[j].v)>0)mpz_swap(mass.v,op.peak[j].v);
    }
}

template<class Value,class Combine>
void binary_power(Value& acc,const Value& seed,mpz_srcptr count,std::optional<Value> square,Combine combine){
    const auto end=mpz_sizeinbase(count,2);
    if(mpz_tstbit(count,0))acc=combine(acc,seed);
    if(end==1)return;
    if(!square)square=combine(seed,seed);
    for(std::size_t at=1;at<end;++at){
        if(mpz_tstbit(count,static_cast<mp_bitcnt_t>(at)))acc=combine(acc,*square);
        if(at+1<end)square=combine(*square,*square);
    }
}

template<class Multiply> class GmpOperators {
    std::size_t width;
    Multiply multiply;

    void pull_peak(Vector& peak,const Matrix& a,const Vector& observed)const{
        for(std::size_t i=0;i<width;++i)if(!empty(observed[i])){
            for(auto k=a.offsets[i];k<a.offsets[i+1];++k)
                numeric_limit::add_product(peak[a.columns[k]].v,observed[i].v,
                                           a.a[i*width+a.columns[k]].v);
        }
    }

    bool unchanged(const Operator& factor,Mask active)const{
        for(std::size_t i=0;i<width;++i){
            const auto keep=static_cast<unsigned long>(bool(active&bit(i)));
            if(mpz_cmp_ui(factor.peak[i].v,keep))return false;
            for(std::size_t j=0;j<width;++j)
                if(mpz_cmp_ui(factor.transform.a[i*width+j].v,i==j?keep:0))return false;
        }
        return true;
    }

    std::optional<Operator> linear_power(const Operator& seed,const Operator& square,mpz_srcptr count)const{
        const auto& base=seed.transform;
        const auto& twice=square.transform;
        for(std::size_t i=0;i<base.a.size();++i)
            if(mpz_cmp(twice.a[i].v,base.a[i].v)<0)return std::nullopt;

        Matrix difference;
        difference.n=width;
        difference.a.resize(base.a.size());
        for(std::size_t i=0;i<base.a.size();++i)
            mpz_sub(difference.a[i].v,twice.a[i].v,base.a[i].v);
        if(!equal(multiply(difference,base).a,difference.a))return std::nullopt;

        // D = M² - M >= 0 and D*M = D. For k >= 2, M^k = M² + (k-2)*D,
        // and the last repetition bounds every repetition after the first.
        Z additional;
        mpz_sub_ui(additional.v,count,2);
        Operator result;
        result.transform.n=width;
        result.transform.a=twice.a;
        for(std::size_t i=0;i<difference.a.size();++i)if(!empty(difference.a[i]))
            numeric_limit::add_product(result.transform.a[i].v,additional.v,difference.a[i].v);
        numeric_limit::check_matrix(result.transform);

        result.peak.resize(width);
        pull_peak(result.peak,base,seed.peak);
        Vector drift(width);
        pull_peak(drift,difference,seed.peak);
        for(std::size_t i=0;i<width;++i){
            if(!empty(drift[i]))numeric_limit::add_product(result.peak[i].v,additional.v,drift[i].v);
            if(mpz_cmp(result.peak[i].v,seed.peak[i].v)<0)result.peak[i]=seed.peak[i];
        }
        return result;
    }

public:
    using Value=Operator;

    GmpOperators(std::size_t width_,Multiply product):width(width_),multiply(product){}

    Operator seed(Mask active)const{return identity(width,active);}

    Operator combine(const Operator& before,const Operator& after)const{
        Operator result{multiply(after.transform,before.transform),Vector(width)};
        // Pull the later peak back to the input columns before taking the maximum.
        pull_peak(result.peak,before.transform,after.peak);
        for(std::size_t j=0;j<width;++j)if(mpz_cmp(result.peak[j].v,before.peak[j].v)<0)
            result.peak[j]=before.peak[j];
        return result;
    }

    void power(Operator& acc,const Operator& seed,mpz_srcptr count,Mask active)const{
        if(!mpz_sgn(count))return;
        if(unchanged(seed,active))return;
        std::optional<Operator> next_power;
        if(mpz_cmp_ui(count,8)>=0){
            next_power=combine(seed,seed);
            try{
                if(equal(seed.transform.a,next_power->transform.a)){
                    acc=combine(acc,*next_power);
                    return;
                }
                if(auto fast=linear_power(seed,*next_power,count)){
                    acc=combine(acc,*fast);
                    return;
                }
            }catch(const numeric_limit::Exceeded&){
                // A trial certificate may need wider intermediates than the binary path.
            }
        }
        binary_power(acc,seed,count,std::move(next_power),
            [this](const auto& a,const auto& b){return combine(a,b);});
    }

    void transfer(Operator& op,const pid_row& r)const{
        const auto source=r.variable[0][0];
        auto& matrix=op.transform;
        for(std::size_t j=0;j<width;++j){
            auto& amount=matrix.a[source*width+j];
            if(empty(amount))continue;
            for(unsigned k=0;k<r.size[2];++k){
                auto& output=matrix.a[r.variable[2][k]*width+j];
                numeric_limit::add(output.v,output.v,amount.v);
            }
            mpz_set_ui(amount.v,0);
        }
        matrix.profiled=false;
        if(r.size[2]>1)peak(op);
    }

    void settle(Operator& op,const pid_row& header,const Payment& child)const{
        const auto timer=header.variable[0][0];
        auto i=op.transform.a.begin()+static_cast<std::ptrdiff_t>(timer*width);
        for(std::size_t j=1;j<width;++j,++i)mpz_set_ui(i->v,0);
        *i=child.residual;
        if(header.size[2]){
            auto& result=op.transform.a[header.variable[2][0]*width+width-1];
            numeric_limit::add(result.v,result.v,child.paid.v);
        }
        op.transform.profiled=false;
        peak(op);
    }
};

struct CoefficientOverflow {};

template<class AddProduct,class Read> class WordOperators {
    static constexpr auto capacity=max_width+1;
    using Cells=std::array<std::uint64_t,capacity*capacity>;
    using Peaks=std::array<std::uint64_t,capacity>;

public:
    struct Value {
        Cells cells{};
        Peaks peak{};
    };

private:
    std::size_t width;
    AddProduct add_product;
    Read read;

    static void add(std::uint64_t& destination,std::uint64_t amount){
        if(amount>std::numeric_limits<std::uint64_t>::max()-destination)throw CoefficientOverflow{};
        destination+=amount;
    }

    void expand_peak(Value& op)const{
        Peaks mass{};
        for(std::size_t i=0;i<width;++i)
            for(std::size_t j=0;j<width;++j)add(mass[j],op.cells[i*width+j]);
        for(std::size_t j=0;j<width;++j)op.peak[j]=std::max(op.peak[j],mass[j]);
    }

    Cells product(const Cells& a,const Cells& b)const{
        Cells out{};
        for(std::size_t i=0;i<width;++i)for(std::size_t k=0;k<width;++k){
            const auto weight=a[i*width+k];
            if(!weight)continue;
            for(std::size_t j=0;j<width;++j)
                if(const auto v=b[k*width+j])add_product(out[i*width+j],weight,v);
        }
        return out;
    }

    Peaks pull(const Peaks& p,const Cells& matrix)const{
        Peaks out{};
        for(std::size_t i=0;i<width;++i)if(p[i])
            for(std::size_t j=0;j<width;++j)
                if(const auto v=matrix[i*width+j])add_product(out[j],p[i],v);
        return out;
    }

    std::optional<Value> linear_power(const Value& base,const Value& square,mpz_srcptr count)const{
        Cells difference{};
        const auto cells=width*width;
        for(std::size_t i=0;i<cells;++i){
            if(square.cells[i]<base.cells[i])return std::nullopt;
            difference[i]=square.cells[i]-base.cells[i];
        }
        if(product(difference,base.cells)!=difference)return std::nullopt;
        const auto additional=read(count)-2;
        auto result=square;
        for(std::size_t i=0;i<cells;++i)if(difference[i])
            add_product(result.cells[i],additional,difference[i]);
        result.peak=pull(base.peak,base.cells);
        const auto drift=pull(base.peak,difference);
        for(std::size_t j=0;j<width;++j){
            if(drift[j])add_product(result.peak[j],additional,drift[j]);
            result.peak[j]=std::max(result.peak[j],base.peak[j]);
        }
        return result;
    }

public:
    WordOperators(std::size_t width_,AddProduct product_,Read read_)
        :width(width_),add_product(product_),read(read_){}

    Value seed(Mask active)const{
        Value result;
        for(std::size_t i=0;i<width;++i)if(active&bit(i))result.cells[i*width+i]=result.peak[i]=1;
        return result;
    }

    Value combine(const Value& before,const Value& after)const{
        Value result{product(after.cells,before.cells),pull(after.peak,before.cells)};
        for(std::size_t j=0;j<width;++j)result.peak[j]=std::max(result.peak[j],before.peak[j]);
        return result;
    }

    void power(Value& acc,const Value& base,mpz_srcptr count,Mask active)const{
        if(!mpz_sgn(count))return;
        const auto original=seed(active);
        if(base.peak==original.peak&&base.cells==original.cells)return;
        std::optional<Value> square;
        if(mpz_cmp_ui(count,8)>=0){
            square=combine(base,base);
            try{
                if(base.cells==square->cells){
                    acc=combine(acc,*square);
                    return;
                }
                if(auto linear=linear_power(base,*square,count)){
                    acc=combine(acc,*linear);
                    return;
                }
            }catch(const CoefficientOverflow&){
                // The wide trial is optional. Try the checked binary product.
            }
        }
        binary_power(acc,base,count,std::move(square),
            [this](const auto& a,const auto& b){return combine(a,b);});
    }

    void transfer(Value& op,const pid_row& row)const{
        const auto base=row.variable[0][0]*width;
        for(std::size_t j=0;j<width;++j)if(const auto amount=op.cells[base+j]){
            for(unsigned k=0;k<row.size[2];++k)add(op.cells[row.variable[2][k]*width+j],amount);
            op.cells[base+j]=0;
        }
        if(row.size[2]>1)expand_peak(op);
    }

    void settle(Value& op,const pid_row& header,const Payment& child)const{
        const auto timer=header.variable[0][0]*width;
        std::fill_n(op.cells.data()+timer,width-1,std::uint64_t{0});
        op.cells[timer+width-1]=read(child.residual.v);
        if(header.size[2])add(op.cells[header.variable[2][0]*width+width-1],read(child.paid.v));
        expand_peak(op);
    }

    template<class Store> Operator widen(const Value& op,Store store)const{
        Operator result;
        result.transform.n=width;
        result.transform.a.resize(width*width);
        result.peak.resize(width);
        for(std::size_t i=0;i<width*width;++i)if(op.cells[i])store(result.transform.a[i],op.cells[i]);
        for(std::size_t i=0;i<width;++i)if(op.peak[i])store(result.peak[i],op.peak[i]);
        return result;
    }
};

template<class Events,class Operators> class Build {
    const Events& events;
    const std::vector<std::size_t>& next;
    Mask unit;
    Operators ops;
    using Value=typename Operators::Value;

    struct ChildCycle {
        const Payment* payment;
        Value factor;
    };

    Mask row(const pid_row& r,Mask active,Value& op)const{
        const auto source=bit(r.variable[0][0]);
        const auto need=source|bits(r,1);
        if((active&need)!=need)return active;
        ops.transfer(op,r);
        return (active^source)|bits(r,2);
    }

    Mask plain(std::size_t from,std::size_t through,Mask mask,Value& op)const{
        while(from<through)mask=row(events[from++].row,mask,op);
        return mask;
    }

    void apply_child(const Payment& child,std::size_t close,Mask& active,Value& op,
                     std::optional<ChildCycle>& last_cycle)const{
        for(std::size_t i=0;i<child.repeat;++i)
            active=plain(child.pc+1,close,child.visits[i],op);
        if(child.repeat<child.visits.size()){
            const auto start=child.visits[child.repeat];
            const auto first=child.visits.begin()+static_cast<std::ptrdiff_t>(child.repeat);
            const auto* previous=last_cycle?last_cycle->payment:nullptr;
            if(!previous||previous->pc!=child.pc||!std::equal(first,child.visits.end(),
                    previous->visits.begin()+static_cast<std::ptrdiff_t>(previous->repeat),previous->visits.end())){
                auto cycle=ops.seed(start|unit);
                for(auto i=child.repeat;i<child.visits.size();++i)
                    plain(child.pc+1,close,child.visits[i],cycle);
                last_cycle.emplace(ChildCycle{&child,std::move(cycle)});
            }
            Z repeat;
            mpz_sub_ui(repeat.v,child.paid.v,static_cast<unsigned long>(child.repeat));
            const auto partial=mpz_fdiv_q_ui(repeat.v,repeat.v,
                static_cast<unsigned long>(child.visits.size()-child.repeat));
            ops.power(op,last_cycle->factor,repeat.v,start|unit);
            active=start;
            for(std::size_t i=0;i<partial;++i)
                active=plain(child.pc+1,close,child.visits[child.repeat+i],op);
        }
        const auto& header=events[child.pc].row;
        const auto timer=header.variable[0][0];
        ops.settle(op,header,child);
        if(empty(child.residual))active&=~bit(timer);
        if(header.size[2])active|=bit(header.variable[2][0]);
    }

    Value phase(const Calendar& calendar,std::size_t index,std::optional<ChildCycle>& last_cycle)const{
        auto active=calendar.masks[index];
        auto result=ops.seed(active|unit);
        const auto& paid=calendar.phases[index];
        auto cursor=paid.begin();
        for(std::size_t pc=0;pc<events.size();){
            const auto& event=events[pc];
            if(!event.kind){active=row(event.row,active,result);++pc;continue;}
            const auto end=next[pc];
            if(cursor!=paid.end()&&cursor->pc==pc){apply_child(*cursor,end-1,active,result,last_cycle);++cursor;}
            pc=end;
        }
        return result;
    }

public:
    Build(const Events& code,const std::vector<std::size_t>& frames,std::size_t variables,Operators operations)
        :events(code),next(frames),unit(bit(variables)),ops(operations){}

    template<class Finish> auto compile(const Calendar& calendar,mpz_srcptr limit,Finish finish)const{
        std::optional<ChildCycle> last_cycle;
        auto result=ops.seed(calendar.key.support|unit);
        const auto prefix=static_cast<unsigned long>(calendar.repeat);
        for(std::size_t i=0;i<prefix&&mpz_cmp_ui(limit,static_cast<unsigned long>(i))>0;++i)
            result=ops.combine(result,phase(calendar,i,last_cycle));
        if(mpz_cmp_ui(limit,prefix)<=0)
            return finish(std::move(result),static_cast<const Value*>(nullptr),limit,Mask{},[](const auto&){});
        const auto period=calendar.phases.size()-prefix;
        if(!period)throw Declined{};
        Z repeats;
        mpz_sub_ui(repeats.v,limit,prefix);
        const auto partial=mpz_fdiv_q_ui(repeats.v,repeats.v,static_cast<unsigned long>(period));
        const auto mask=calendar.masks[prefix];
        std::array<std::optional<Value>,4> tail;
        std::optional<Value> cycle;
        if(mpz_sgn(repeats.v)){
            cycle=ops.seed(mask|unit);
            for(std::size_t i=0;i<period;++i){
                auto step=phase(calendar,prefix+i,last_cycle);
                cycle=ops.combine(*cycle,step);
                if(i<partial&&i<tail.size())tail[i]=std::move(step);
            }
        }
        const auto suffix=[&](const auto& consume){
            for(std::size_t i=0;i<partial;++i){
                if(i<tail.size()&&tail[i])consume(*tail[i]);
                else consume(phase(calendar,prefix+i,last_cycle));
            }
        };
        return finish(std::move(result),cycle?&*cycle:nullptr,repeats.v,mask|unit,suffix);
    }

    Value compose(const Calendar& calendar,mpz_srcptr limit)const{
        return compile(calendar,limit,[this](Value result,const Value* cycle,mpz_srcptr repeats,
                                             Mask active,const auto& suffix){
            if(cycle)ops.power(result,*cycle,repeats,active);
            suffix([&](const auto& step){result=ops.combine(result,step);});
            return result;
        });
    }
};

inline void check_peak(const Operator& op,const Vector& state){
    const auto limit=numeric_limit::bits;
    if(!limit)return;
    Z mass=op.peak.back();
    for(std::size_t i=0;i<state.size();++i)
        numeric_limit::add_product(mass.v,op.peak[i].v,state[i].v);
    const auto upper=mpz_sizeinbase(mass.v,2);
    if(upper>limit||upper>numeric_limit::aggregate_bits/state.size())throw Declined{};
}

template<class T> std::size_t storage(const std::vector<T>& values){return values.capacity()*sizeof(T);}
inline std::size_t storage(const Z& value){return mpz_size(value.v)*sizeof(mp_limb_t);}
inline std::size_t storage(const Vector& values){
    auto size=values.capacity()*sizeof(Z);
    for(const auto& value:values)size+=storage(value);
    return size;
}

inline std::size_t storage(const std::unique_ptr<Prepared>& saved){
    if(!saved)return 0;
    const auto& matrix=saved->matrix.transform;
    return sizeof(*saved)+storage(saved->steps)+storage(saved->matrix.peak)+storage(matrix.a)+
        storage(matrix.offsets)+storage(matrix.columns)+storage(matrix.small);
}

inline std::size_t storage(const std::unique_ptr<Variant>& variant){
    if(!variant)return 0;
    const auto& calendar=variant->calendar;
    auto size=sizeof(*variant)+storage(calendar.key.control)+storage(calendar.masks)+storage(calendar.phases);
    for(const auto& phase:calendar.phases){
        size+=storage(phase);
        for(const auto& call:phase)size+=storage(call.visits)+storage(call.paid)+storage(call.residual);
    }
    return size+storage(variant->prepared[0])+storage(variant->prepared[1]);
}

inline std::size_t storage(const Cache& saved){
    return sizeof(saved)+storage(saved.cone.coordinates)+storage(saved.variants[0])+storage(saved.variants[1]);
}

inline bool remember(Cache& cache,std::unique_ptr<Variant> variant){
    const auto needed=sizeof(cache)+storage(cache.cone.coordinates)+storage(variant);
    if(needed>cache_bytes)return false;
    if(needed+storage(cache.variants[0])<=cache_bytes)cache.variants[1]=std::move(cache.variants[0]);
    else cache.variants[1].reset();
    cache.variants[0]=std::move(variant);
    return true;
}

inline bool remember(Cache& cache,Variant& variant,std::unique_ptr<Prepared> prepared){
    auto& known=variant.prepared;
    auto needed=storage(cache)-storage(known[1])+storage(prepared);
    if(needed<=cache_bytes)known[1]=std::move(known[0]);
    else if(needed-storage(known[0])<=cache_bytes)known[1].reset();
    else return false;
    known[0]=std::move(prepared);
    return true;
}

}
#endif
