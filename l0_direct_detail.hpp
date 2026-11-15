/* Exact small-horizon execution of already prepared flat calendars.
   No new proof, retained recipe or persistent format is introduced. */
bool flat_direct_selected(const FlatCooked&plan,const Vector&input,mpz_srcptr horizon){
    if(plan.control.names.size()>6||mpz_cmp_ui(horizon,4096)>0||mpz_sgn(horizon)<=0)return false;
    std::size_t bits=0;for(const auto&value:input)if(nonzero(value))bits=std::max(bits,static_cast<std::size_t>(mpz_sizeinbase(value.v,2)));
    if(bits>65534)return false;const auto steps=mpz_get_ui(horizon);return plan.original.size()<=(65534-bits)/(2*steps);
}
void flat_numeric_pass(const std::vector<pid_row>&rows,Vector&values,d0::l0::Statistics&stats){
    for(const auto&r:rows){++stats.row_visits;bool enabled=true;for(unsigned j=0;j<r.size[1];++j)if(!nonzero(values[r.variable[1][j]])){enabled=false;break;}if(!enabled)continue;
        auto source=r.variable[0][0];if(r.size[0]==2){const auto other=r.variable[0][1];if(mpz_cmp(values[source].v,values[other].v)>0)source=other;const auto bank=source==r.variable[0][0]?other:r.variable[0][0];mpz_sub(values[bank].v,values[bank].v,values[source].v);}
        auto&q=values[source];if(!nonzero(q))continue;
        if(r.size[2]&&!nonzero(values[r.variable[2][0]])){if(r.size[2]==2)mpz_add(values[r.variable[2][1]].v,values[r.variable[2][1]].v,q.v);mpz_swap(values[r.variable[2][0]].v,q.v);}
        else if(r.size[2]==2&&!nonzero(values[r.variable[2][1]])){mpz_add(values[r.variable[2][0]].v,values[r.variable[2][0]].v,q.v);mpz_swap(values[r.variable[2][1]].v,q.v);}
        else{for(unsigned j=0;j<r.size[2];++j)mpz_add(values[r.variable[2][j]].v,values[r.variable[2][j]].v,q.v);mpz_set_ui(q.v,0);}
    }++stats.literal_passes;
}
struct DirectAdvance {Z words;std::optional<std::size_t> critical,stop_phase;bool permanent=false,finished=false;};
DirectAdvance flat_direct_jump(const FlatCycle&cycle,Vector&values,unsigned long remaining,std::optional<std::size_t>stop,bool details){
    DirectAdvance out;const auto&word=cycle.word;const auto width=word.width;unsigned long count=remaining/static_cast<unsigned long>(word.phases);std::size_t required=word.warm;
    for(const auto&clock:word.outputs){if(!clock)return out;required=std::max(required,clock->warm);}if(count<=required)return out;
    Vector initial=values;initial.emplace_back();std::size_t warm_valid=0;
    for(std::size_t k=0;k<required;++k){
        for(std::size_t index=0;index<word.actions.size();++index){const auto&action=word.actions[index];bool invalid=false;
            for(const auto&guard:action.guards)if(positive(dot(word.forms[guard.reader],initial))!=guard.expected){invalid=true;break;}
            if(!invalid&&action.comparison)invalid=positive(dot(word.forms[*action.comparison],initial))==action.left;
            const bool end=index+1==word.actions.size()||word.actions[index+1].phase!=action.phase;
            if(!invalid&&end&&stop){const auto reader=cycle.stops[*stop][action.phase];if(!reader)throw std::logic_error("missing direct full-boundary reader");invalid=!nonzero(dot(word.forms[*reader],initial));}
            if(invalid){out.critical=action.phase;break;}
        }
        if(out.critical)break;initial=matvec(word.matrix,initial);++warm_valid;
    }
    if(out.critical){if(warm_valid){mpz_set_ui(out.words.v,static_cast<unsigned long>(warm_valid));initial.resize(width);values=std::move(initial);}return out;}
    const auto following=matvec(word.matrix,initial);std::vector<std::optional<std::pair<Z,Z>>> numeric(word.forms.size());bool permanent=true;
    auto sequence=[&](std::size_t reader)->const std::pair<Z,Z>&{auto&entry=numeric[reader];if(!entry){auto a=dot(word.forms[reader],initial),d=dot(word.forms[reader],following);mpz_sub(d.v,d.v,a.v);entry.emplace(std::move(a),std::move(d));}return *entry;};
    auto forever=[&](const Z&a,const Z&d,const Z&gain,bool expected){if(positive(a)!=expected)return false;if(expected?mpz_sgn(d.v)>=0:mpz_sgn(d.v)<=0)return true;if(nonzero(gain))return false;Z after;mpz_add(after.v,a.v,d.v);return positive(after)==expected;};
    auto test=[&](std::size_t reader,bool expected,bool zero){const auto&coefficients=sequence(reader);const auto&a=coefficients.first;const auto&d=coefficients.second;const auto&gain=word.clocks[reader]->factor;
        permanent=permanent&&forever(a,d,gain,expected);const auto tail=count>required?count-static_cast<unsigned long>(required)-1:0;Z horizon(tail);auto date=zero?scalar_zero(a,d,gain,horizon):scalar_exit(a,d,gain,expected,horizon);if(date)count=std::min(count,static_cast<unsigned long>(required)+mpz_get_ui(date->v));};
    for(const auto&action:word.actions){for(const auto&guard:action.guards)test(guard.reader,guard.expected,false);if(action.comparison)test(*action.comparison,!action.left,false);}
    if(stop)for(std::size_t phase=0;phase<word.phases;++phase){
        const auto reader=cycle.stops[*stop][phase];
        if(!reader)throw std::logic_error("missing direct full-boundary reader");
        const auto previous=count;
        test(*reader,true,true);
        // A strict reduction excludes a tie with a policy exit and keeps
        // the first phase when two STOP readers hit the same word.
        if(count<previous)out.stop_phase=phase;
    }
    // The bounded caller needs only the original-PC STOP certificate. Every
    // future phase is already positive under the permanent policy, so there
    // is no output coordinate to materialize, even for expanding observers.
    if(permanent&&stop&&!details){out.permanent=true;out.finished=true;return out;}
    if(!count)return out;Vector result(width);const auto offset=count-static_cast<unsigned long>(required);std::vector<std::pair<const Z*,Z>> sums;
    for(std::size_t j=0;j<width;++j){result[j]=initial[j];Z drift;mpz_sub(drift.v,following[j].v,initial[j].v);if(!nonzero(drift)||!offset)continue;const auto&gain=word.outputs[j]->factor;const Z*sum=nullptr;
        for(const auto&known:sums)if(equal(gain,*known.first)){sum=&known.second;break;}
        if(!sum){Z value;if(!nonzero(gain))mpz_set_ui(value.v,1);else if(mpz_cmp_ui(gain.v,1)==0)mpz_set_ui(value.v,offset);else{mpz_pow_ui(value.v,gain.v,offset);mpz_sub_ui(value.v,value.v,1);Z denominator=gain;mpz_sub_ui(denominator.v,denominator.v,1);mpz_divexact(value.v,value.v,denominator.v);}sums.emplace_back(&gain,std::move(value));sum=&sums.back().second;}
        mpz_addmul(result[j].v,drift.v,sum->v);if(mpz_sgn(result[j].v)<0)throw std::logic_error("negative direct prepared output");
    }values=std::move(result);mpz_set_ui(out.words.v,count);out.permanent=permanent;return out;
}
