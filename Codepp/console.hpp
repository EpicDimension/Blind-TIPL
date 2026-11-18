#ifndef PID_CONSOLE_HPP
#define PID_CONSOLE_HPP

#include "console_input.hpp"
#include "console_mode.hpp"
#include "console_terminal.hpp"
#include "instruction_limit.hpp"
#include "worker_process.hpp"
#include <algorithm>
#include <chrono>
#include <deque>
#include <iomanip>
#include <istream>
#include <memory>
#include <string_view>
#include <utility>
#include <unordered_map>

namespace d0::console {

struct History {
    std::deque<std::string> pids,states;

    static void remember(std::deque<std::string>& history,std::string_view text,std::size_t capacity){
        const auto previous=std::find(history.begin(),history.end(),text);
        if(previous!=history.end())history.erase(previous);
        else if(history.size()==capacity)history.pop_front();
        history.emplace_back(text);
    }
    void pid(std::string_view text){remember(pids,text,64);}
    void state(std::string_view text){remember(states,text,32);}
    std::vector<const std::string*> lines(bool choosing)const{
        const auto& history=choosing?pids:states;
        std::vector<const std::string*> out;
        out.reserve(history.size());
        for(const auto& entry:history)out.push_back(&entry);
        return out;
    }
};

using Clock=std::chrono::steady_clock;

struct BatchOutput {
    explicit BatchOutput(bool enabled):enabled(enabled){}
    bool enabled;
    std::size_t lines=0;
    void flush(){std::cout.flush();lines=0;}
    void line(){if(!enabled||++lines==32)flush();}
};

inline void metrics(BatchOutput& output,std::size_t bytes,Clock::duration elapsed={}){
    std::cout<<std::fixed<<std::setprecision(4)<<static_cast<double>(bytes)/1000.0
             <<" KB, "<<std::chrono::duration<double,std::milli>(elapsed).count()<<" ms\n";
    output.line();
}

inline std::size_t growth(Engine& engine,std::size_t& retained){
    const auto before=retained;
    retained=engine.console_retained_bytes();
    return retained>before?retained-before:0;
}

struct BatchInput {
    std::istream& stream;
    bool first_line=true;
    bool can_read_ahead=true;

    std::optional<std::string> read(){
        std::string line;
        bool oversized=false,discard=false;
        // The first line can contain a UTF-8 BOM, and any line can end in CRLF.
        while(read_framed_line(stream,line,oversized,discard,line_limit+(first_line?4:1))){
            const auto has_bom=first_line&&line.compare(0,3,"\xef\xbb\xbf")==0;
            first_line=false;
            if(oversized)continue;
            if(has_bom){
                line.erase(0,3);
                if(line.empty()&&stream.eof())return std::nullopt;
            }
            if(!line.empty()&&line.back()=='\r')line.pop_back();
            if(line.size()<=line_limit)return line;
        }
        return std::nullopt;
    }
};

enum class SessionExit {done,failed,restart,cancelled};

inline constexpr std::string_view worker_version="pid-tree-v1:console2";

inline std::size_t worker_number(std::string_view text){
    std::size_t number=0;
    const auto parsed=std::from_chars(text.data(),text.data()+text.size(),number);
    if(parsed.ec!=std::errc{}||parsed.ptr!=text.data()+text.size())throw std::runtime_error("invalid console worker number");
    return number;
}

inline std::string duration_text(Clock::duration time){
    return std::to_string(std::chrono::duration_cast<std::chrono::nanoseconds>(time).count());
}

inline Clock::duration worker_duration(std::string_view time){
    return std::chrono::duration_cast<Clock::duration>(std::chrono::nanoseconds(worker_number(time)));
}

class CalculationWorker {
    Engine engine;
    std::optional<RecoveryCache> memory;
    struct Fallback {
        std::optional<RecoveryCache> cache;
        std::unique_ptr<Engine> recovered;
        Fallback(){cache.emplace();}
    };
    std::unordered_map<std::string,std::unique_ptr<Fallback>> fallbacks;
    std::optional<SqliteWindow> window;
    std::string path, current;
    ProgramRequest request;
    Analysis analysis;
    Engine* selected=&engine;
    std::size_t retained=0;
    bool skip_disk_checkpoint=false;

    struct Confirmation {
        std::string changes;
        char condition='-';  // R retains the in-memory fallback, D commits to disk.
        std::size_t bytes=0;
        Clock::duration time{};
    };

    struct UnconfirmedCheckpoint:std::runtime_error {using std::runtime_error::runtime_error;};

    template<class Capture>
    static std::string recovery_delta(Capture capture){
        RecoveryCheckpoint delta;
        try{delta=capture();}
        catch(const std::bad_alloc&){throw;}
        catch(const std::exception& error){throw UnconfirmedCheckpoint(error.what());}
        if(delta.journal_full)throw UnconfirmedCheckpoint("GMP recovery journal is full");
        return std::move(delta.changes);
    }
    Fallback& fallback(const std::string& pid){
        auto& found=fallbacks[pid];
        if(!found)found=std::make_unique<Fallback>();
        return *found;
    }

    Confirmation confirm(std::size_t remaining,bool leaving=false,bool final=false,bool evaluating=false){
        if(path.empty()){
            return {memory?recovery_delta([&]{return engine.checkpoint_recovery(*memory,{},remaining);}):
                          std::string{},'-'};
        }
        if(!RecoveryCache::available())throw std::runtime_error("SQLite support was disabled at build time");
        if(evaluating&&fallbacks.find(current)==fallbacks.end()&&!selected->console_checkpoint_pending())
            return {};
        if(!skip_disk_checkpoint||leaving){
            const auto start=Clock::now();
            try{
                if(leaving&&window)window->retry_write();
                const auto bytes=selected->checkpoint_console(path,request,window?&*window:nullptr);
                if(leaving&&window)window->finish_batch_pid(final);
                const auto elapsed=Clock::now()-start;
                auto old=fallbacks.find(current);
                if(old!=fallbacks.end()){
                    if(selected==&engine)fallbacks.erase(old);
                    else old->second->cache.reset();
                }
                return {{},'D',bytes,elapsed};
            }catch(const std::bad_alloc&){throw;}
            catch(const SqliteWriteDenied& error){
                if(leaving)throw std::runtime_error(std::string("SQLite: ")+error.what());
                skip_disk_checkpoint=true;
            }catch(const SqliteCheckpointBlocked& error){
                if(leaving)throw std::runtime_error(std::string("SQLite: ")+error.what());
                skip_disk_checkpoint=true;
            }catch(const std::exception& error){
                if(leaving)throw std::runtime_error(std::string("SQLite: ")+error.what());
            }
        }
        return {recovery_delta([&]{
            auto& backup=fallback(current);
            if(!backup.cache)backup.cache.emplace();
            return selected->checkpoint_recovery_for(*backup.cache,request.pid.v,&request.limits,remaining);
        }),'R'};
    }

    static void send(char type,std::initializer_list<std::string_view> fields={}){
        worker::write_frame(std::cout,worker::pack(type,fields));
    }
    static void publish(char type,std::string_view body,const Confirmation& saved,std::string_view pid){
        const std::string_view status(&saved.condition,1);
        send(type,{body,saved.changes,status,pid,std::to_string(saved.bytes),duration_text(saved.time)});
    }

    void select(std::string_view pid,bool recover,std::size_t remaining){
        const auto start=Clock::now();
        // PID size is bounded by framing. The numerical quota limits state.
        if(pid.size()>line_limit||!decimal(pid)){send('I');return;}
        const auto first=pid.find_first_not_of('0');
        if(first==pid.npos){send('I');return;}
        Z key{std::string(pid.substr(first))};
        ResolveSource source=ResolveSource::cooked;
        const auto normalized=key.str();
        const instruction_limit::Scope instructions;
        const numeric_limit::Scope numeric(numeric_limit::console_bits);
        auto known=fallbacks.find(normalized);
        selected=&engine;
        if(known!=fallbacks.end()&&known->second->recovered){
            selected=known->second->recovered.get();
            analysis=selected->analyze(key.v,&request.limits);
            source=ResolveSource::ram;
        }else{
            analysis=engine.resolve(key.v,&request.limits,path,true,&source,window?&*window:nullptr);
        }
        current=normalized;
        request.pid=std::move(key);
        const auto elapsed=Clock::now()-start;
        const auto bytes=source==ResolveSource::ram?0:growth(engine,retained);
        const auto result=worker::pack('S',{std::to_string(analysis.width),std::to_string(bytes),duration_text(elapsed),current});
        if(recover){publish('A',result,{},current);return;}
        worker::inject_failure(pid,"before_checkpoint");
        const auto saved=confirm(worker::failure_at(pid,"journal_full")?0:remaining);
        worker::inject_failure(pid,"after_checkpoint");
        publish('A',result,saved,current);
    }

    void evaluate(std::string_view line,std::size_t& remaining,bool ordinary=false){
        auto entry=parse_input(line,analysis.width,line_limit);
        if(!entry){send('I');return;}
        const bool sweep=entry->sweep<entry->values.size();
        if(ordinary&&sweep)throw std::invalid_argument("range inside console worker block");
        if(sweep&&mpz_sgn(entry->values[entry->sweep].v)==0&&
            std::none_of(entry->values.begin(),entry->values.end(),[](const Z& z){return mpz_sgn(z.v)!=0;}))
            mpz_set_ui(entry->values[entry->sweep].v,1);
        Clock::duration elapsed{};
        const Z one(1ul);
        const numeric_limit::Scope numeric(numeric_limit::console_bits);
        for(;;){
            const auto start=Clock::now();
            const auto values=selected->apply_analyzed(analysis.id,entry->values,one.v);
            elapsed+=Clock::now()-start;
            const auto body=format_state(values,entry->marked);
            worker::inject_failure(line,"before_checkpoint");
            const auto saved=confirm(worker::failure_at(line,"journal_full")?0:remaining,false,false,true);
            worker::inject_failure(line,"after_checkpoint");
            if(!saved.changes.empty()){
                const auto overhead=worker::Journal::overhead;
                remaining-=std::min(remaining,saved.changes.size()+overhead);
            }
            if(!sweep){
                const auto bytes=selected==&engine?growth(engine,retained):0;
                const auto result=worker::pack('V',{body,std::to_string(bytes),duration_text(elapsed)});
                publish('A',result,saved,current);
                return;
            }
            publish('D',body,saved,current);
            if(mpz_cmp(entry->values[entry->sweep].v,entry->upper.v)>=0)break;
            mpz_add_ui(entry->values[entry->sweep].v,entry->values[entry->sweep].v,1);
        }
        const auto bytes=selected==&engine?growth(engine,retained):0;
        const auto result=worker::pack('M',{std::to_string(bytes),duration_text(elapsed)});
        publish('A',result,{},current);
    }

    bool evaluate_row(std::string_view line,std::size_t& remaining,bool ordinary=false){
        try{
            if(worker::failure_at(line,"await_interrupt"))
                for(;;)std::this_thread::sleep_for(std::chrono::seconds(1));
            worker::inject_failure(line,"before_request");
            evaluate(line,remaining,ordinary);
        }catch(const std::bad_alloc&){worker::allocation_failed();}
        catch(const UnconfirmedCheckpoint& error){send('F',{error.what()});return false;}
        catch(const std::exception& error){send('X',{error.what()});}
        return true;
    }
public:
    CalculationWorker(std::string_view database,bool batch,Mode mode):path(database){
        request.limits=mode_limits(mode);
        if(path.empty()&&RecoveryCache::available()){
            memory.emplace();
            engine.track_recovery_cache();
        }else engine.track_console_cache(!path.empty());
        if(batch&&!path.empty())window.emplace(path);
        retained=engine.console_retained_bytes();
    }

    void run(){
        send('H',{worker_version});
        std::string message;
        while(worker::read_frame(std::cin,message)){
            if(message.empty())throw std::runtime_error("empty console worker request");
            const auto command=message[0];
            auto fields=std::string_view(message).substr(1);
            // The next request may find a repaired or replaced cache.
            // BUSY remains under the window's backoff.
            skip_disk_checkpoint=false;
            if(command=='G'){
                auto remaining=worker_number(worker::field(fields));
                while(!fields.empty())
                    if(!evaluate_row(worker::field(fields),remaining,true))return;
                continue;
            }
            const auto value=worker::field(fields);
            const auto argument=worker::field(fields);
            worker::complete(fields);
            try{
                if(command=='S')worker::inject_failure(value,"before_request");
                if(command=='J'){
                    if(value.empty()){if(memory)memory->replay(argument);}
                    else fallback(std::string(value)).cache->replay(argument);
                    send('K');
                }else if(command=='R'){
                    if(memory&&argument=="1"){
                        engine.restore_recovery(*memory,{});
                        retained=engine.console_retained_bytes();
                    }else if(!value.empty()&&argument=="1"){
                        auto& backup=fallback(std::string(value));
                        backup.recovered=std::make_unique<Engine>();
                        backup.recovered->restore_recovery(*backup.cache,{});
                        backup.recovered->require_console_checkpoint();
                    }
                    send('K');
                }else if(command=='S'||command=='C'){
                    select(value,command=='C',worker_number(argument));
                }else if(command=='E'){
                    auto remaining=worker_number(argument);
                    if(!evaluate_row(value,remaining))return;
                }else if(command=='L'){
                    const auto saved=confirm(worker_number(argument),true,value=="1");
                    publish('A',"L",saved,current);
                    if(auto old=fallbacks.find(current);old!=fallbacks.end()){
                        selected=&engine;
                        fallbacks.erase(old);
                    }
                    current.clear();
                }else throw std::runtime_error("unknown console worker request");
            }catch(const std::bad_alloc&){worker::allocation_failed();}
            catch(const UnconfirmedCheckpoint& error){send('F',{error.what()});return;}
            catch(const std::exception& error){send('X',{error.what()});}
        }
        if(window)window->close();
    }
};

inline int run_worker(){
    std::string message;
    if(!worker::read_frame(std::cin,message))return 0;
    auto payload=std::string_view(message);
    const auto path=worker::field(payload);
    const auto batch=worker::field(payload)=="1";
    const auto option=worker::field(payload);
    worker::complete(payload);
    const auto mode=option.empty()?std::optional<Mode>{Mode::canonical}:parse_mode(option);
    if(!mode)throw std::runtime_error("invalid console worker mode");
    CalculationWorker(path,batch,*mode).run();
    return 0;
}

class RemoteConsole {
    worker::Process process;
    worker::Journal journal;
    std::unordered_map<std::string,worker::Journal> debt;
    static constexpr std::size_t debt_overhead=sizeof(decltype(debt)::value_type)+4*sizeof(void*);
    std::size_t remaining=worker::journal_limit;
    std::size_t saved_bytes=0;
    Clock::duration saved_time{};
    const char* executable;
    const std::string& path;
    Mode mode;
    bool batch;
    const SweepSignal* cancellation;

    struct CalculationError:std::runtime_error {using std::runtime_error::runtime_error;};

    template<class Use> bool receive(Use use){
        const auto message=process.receive();
        if(message.empty())throw std::runtime_error("empty console worker response");
        auto payload=std::string_view(message).substr(1);
        if(message[0]=='I'){worker::complete(payload);return true;}
        if(message[0]=='X'||message[0]=='F'){
            const auto error=worker::field(payload);
            worker::complete(payload);
            if(message[0]=='F'){
                process.stop();
                throw std::runtime_error(std::string(error));
            }
            throw CalculationError(std::string(error));
        }
        if(message[0]!='A'&&message[0]!='D')throw std::runtime_error("invalid console worker response");
        const auto body=worker::field(payload), change=worker::field(payload), status=worker::field(payload),
            pid=worker::field(payload);
        const auto bytes=worker_number(worker::field(payload));
        const auto time=worker_duration(worker::field(payload));
        worker::complete(payload);
        try{
            if(status=="R"){
                if(pid.empty())throw std::runtime_error("missing recovery PID");
                auto [item,inserted]=debt.try_emplace(std::string(pid));
                const auto extra=inserted?debt_overhead+item->first.capacity():0;
                try{
                    if(extra>remaining)throw std::length_error("GMP recovery journal is full");
                    const auto before=item->second.bytes();
                    item->second.append(change,remaining-extra);
                    remaining-=extra+item->second.bytes()-before;
                }catch(...){
                    if(inserted)debt.erase(item);
                    throw;
                }
            }else if(status=="D"){
                if(!change.empty())throw std::runtime_error("invalid durable worker response");
                if(auto paid=debt.find(std::string(pid));paid!=debt.end()){
                    remaining+=debt_overhead+paid->first.capacity()+paid->second.bytes();
                    debt.erase(paid);
                    if(debt.empty())decltype(debt){}.swap(debt);
                }
            }else if(status=="-"){
                if(!change.empty()&&!path.empty())throw std::runtime_error("invalid recovery delta");
                const auto before=journal.bytes();
                journal.append(change,remaining);
                remaining-=journal.bytes()-before;
            }else throw std::runtime_error("invalid console confirmation");
        }catch(...){process.stop();throw;}
        saved_bytes+=bytes;
        saved_time+=time;
        if(!body.empty()&&body.front()=='L'){
            const auto metrics=worker::pack('M',{std::to_string(saved_bytes),duration_text(saved_time)});
            saved_bytes=0;saved_time={};
            use(message.front(),metrics);
            return true;
        }
        use(message.front(),body);
        return message[0]=='A';
    }

    void start(std::string_view active){
        process.start(executable,"--pid-console-worker");
        process.send(worker::pack('B',{path,batch?"1":"0",mode_option(mode)}).substr(1));
        if(process.receive()!=worker::pack('H',{worker_version}))throw std::runtime_error("incompatible console worker");
        const auto replay=[&](std::string_view pid,const worker::Journal& data){
            data.replay([&](std::string_view rows){
                process.send(worker::pack('J',{pid,rows}));
                if(process.receive()!="K")throw std::runtime_error("cannot reopen console cache");
            });
        };
        if(path.empty()){
            replay({},journal);
            process.send(worker::pack('R',{"",journal.empty()?"0":"1"}));
            if(process.receive()!="K")throw std::runtime_error("cannot restore console cache");
        }else for(const auto& [pid,data]:debt){
            replay(pid,data);
            process.send(worker::pack('R',{pid,"1"}));
            if(process.receive()!="K")throw std::runtime_error("cannot restore pending console cache");
        }
        if(!active.empty()){
            process.send(worker::pack('C',{active,std::to_string(remaining)}));
            receive([](char,std::string_view){});
        }
    }

    void ensure_running(std::string_view active){
        try{if(!process.running())start(active);}
        catch(...){process.stop();throw;}
    }

    std::size_t request_budget(std::string_view pid)const{
        const auto overhead=worker::Journal::overhead+
            (path.empty()?0:debt_overhead+std::max<std::size_t>(32,pid.size()+pid.size()/2));
        return remaining>overhead?remaining-overhead:0;
    }
public:
    RemoteConsole(const char* image,const std::string& database,const SweepSignal* signal,Mode mode):
        executable(image),path(database),mode(mode),batch(signal!=nullptr),cancellation(signal){
        if(cancellation)process.watch(*cancellation);
    }
    ~RemoteConsole(){process.finish();}

    bool cancelled()const{return cancellation&&cancellation->stopped();}

    void cancel(){
        process.stop();
        process.end_cancellation();
        cancellation=nullptr;
    }

    template<class Use> bool request(char op,std::string_view value,std::string_view active,Use use){
        const bool evaluating=op=='E';
        std::optional<SweepSignal> signal;
        if(evaluating&&!batch)signal.emplace();
        ensure_running(active);
        const auto budget=std::to_string(request_budget(op=='S'?value:active));
        process.send(worker::pack(op,{value,budget}));
        if(evaluating){
            while(!receive(use)){
                if(cancelled()||(signal&&signal->stopped())){process.stop();return false;}
            }
        }else receive(use);
        return true;
    }

    struct BlockResult {std::size_t completed;bool cancelled;};

    template<class Begin,class Use,class Error>
    BlockResult request_block(const std::vector<std::string_view>& rows,std::string_view active,
                              Begin begin,Use use,Error error){
        std::size_t row=0;
        bool prepare_retried=false;
        while(row<rows.size()){
            if(cancelled())return {row,true};
            std::string request;
            try{
                ensure_running(active);
                request=worker::pack_block(request_budget(active),rows,row);
            }catch(const std::exception& failure){
                process.stop();
                if(cancelled())return {row,true};
                if(!prepare_retried){prepare_retried=true;continue;}
                begin(row);
                error(failure.what());
                ++row;
                return {row,false};
            }
            prepare_retried=false;
            bool begun=false;
            const auto begin_row=[&]{
                if(!begun){begin(row);begun=true;}
            };
            try{
                process.send(request);
                while(row<rows.size()){
                    try{
                        if(!receive([&](char type,std::string_view body){
                            begin_row();
                            use(type,body);
                        }))
                            throw std::runtime_error("unexpected range inside console worker block");
                        begin_row();  // Invalid rows are confirmed by an empty reply.
                    }catch(const CalculationError& failure){
                        if(cancelled())return {row,true};
                        begin_row();
                        error(failure.what());
                    }
                    ++row;
                    if(cancelled())return {row,true};
                    begun=false;
                }
            }catch(const std::exception& failure){
                process.stop();
                if(cancelled())return {row,true};
                begin_row();
                error(failure.what());
                ++row;
            }
        }
        return {row,false};
    }
};

inline SessionExit run_remote_session(const char* executable,const std::string& path,bool tty,
                                      BatchInput* batch,bool& restart_allowed,Mode mode){
    std::optional<SweepSignal> signal;
    if(batch)signal.emplace();
    RemoteConsole remote(executable,path,signal?&*signal:nullptr,mode);
    History history;
    std::string active;
    std::size_t width=0;
    BatchOutput output(batch!=nullptr);
    const auto report=[&](std::string_view body){
        if(body.empty())return;
        body.remove_prefix(1);
        const auto bytes=worker_number(worker::field(body));
        const auto time=worker_duration(worker::field(body));
        worker::complete(body);
        metrics(output,bytes,time);
    };
    const auto leave=[&](bool final){
        try{
            remote.request('L',final?"1":"0",active,[&](char,std::string_view body){report(body);});
            if(batch)output.flush();
            return true;
        }catch(const std::exception& error){
            if(batch)output.flush();
            if(remote.cancelled())return false;
            std::cerr<<error.what()<<'\n';
            return false;
        }
    };
    const auto cancel=[&]{
        output.flush();
        remote.cancel();
        if(!active.empty()&&!path.empty()&&!leave(true))return SessionExit::failed;
        return SessionExit::cancelled;
    };
    const auto echo=[&](const std::string& prompt,const std::string& line){
        std::cout<<prompt<<line<<'\n';
        output.line();
    };
    const auto ordinary=[](std::string_view line){
        return !line.empty()&&line!="0"&&line.find('-')==line.npos;
    };
    const auto read_result=[&](bool& ran,char type,std::string_view body){
        if(type=='D'){std::cout<<body<<'\n';output.line();ran=true;}
        else if(!body.empty()&&body.front()=='V'){
            body.remove_prefix(1);
            const auto value=worker::field(body);
            const auto bytes=worker_number(worker::field(body));
            const auto elapsed=worker_duration(worker::field(body));
            worker::complete(body);
            std::cout<<value<<'\n';output.line();
            metrics(output,bytes,elapsed);
            ran=true;
        }else if(ran)report(body);
    };
    std::deque<std::string> pending;
    const auto next_batch=[&]() -> std::optional<std::string> {
        if(pending.empty())return batch->read();
        auto line=std::move(pending.front());
        pending.pop_front();
        return line;
    };
    for(;;){
        if(remote.cancelled())return cancel();
        const auto prompt=active.empty()?"0> ":std::to_string(width)+"> ";
        std::optional<std::string> input;
        if(batch)input=next_batch();
        else input=read_line(prompt,tty?history.lines(active.empty()):std::vector<const std::string*>{},tty);
        if(remote.cancelled())return cancel();
        if(!input){
            if(batch&&(batch->stream.bad()||!batch->stream.eof())){
                output.flush();
                if(!active.empty())leave(true);
                std::cerr<<"Cannot read batch file\n";return SessionExit::failed;
            }
            if(batch){std::cout<<prompt<<'\n';output.flush();}
            if(!active.empty()){
                if(!leave(true))return remote.cancelled()?cancel():SessionExit::failed;
                if(batch)std::cout<<"0> \n"<<std::flush;
            }
            return SessionExit::done;
        }
        auto line=trim(*input);
        if(batch&&batch->can_read_ahead&&!active.empty()&&ordinary(line)
           &&input->size()<=worker::block_bytes){
            std::vector<std::string> raw;
            raw.reserve(worker::block_lines);
            auto bytes=input->size();
            raw.push_back(std::move(*input));
            while(raw.size()<worker::block_lines){
                if(remote.cancelled())return cancel();
                auto next=next_batch();
                if(!next)break;
                if(!ordinary(trim(*next))||next->size()>worker::block_bytes-bytes){
                    pending.push_front(std::move(*next));
                    break;
                }
                bytes+=next->size();
                raw.push_back(std::move(*next));
            }
            if(raw.size()>1){
                std::vector<std::string_view> rows;
                rows.reserve(raw.size());
                for(const auto& item:raw)rows.push_back(trim(item));
                bool first_result=true;
                const auto result=remote.request_block(rows,active,[&](std::size_t i){
                    echo(prompt,raw[i]);
                },[&](char type,std::string_view body){
                    bool ran=false;
                    read_result(ran,type,body);
                    if(first_result&&ran){
                        output.flush();
                        first_result=false;
                    }
                },[&](const char* error){output.flush();std::cerr<<error<<'\n';});
                if(result.cancelled)return cancel();
                for(auto i=raw.size();i>result.completed;--i)pending.push_front(std::move(raw[i-1]));
                output.flush();
                continue;
            }
            // Use the single-row path for a block ending at the next barrier.
            *input=std::move(raw.front());
            line=trim(*input);
        }
        bool echoed=false;
        const auto echo_once=[&]{
            if(batch&&!echoed){echo(prompt,*input);echoed=true;}
        };
        if(active.empty()||line.empty()||line=="0")echo_once();
        if(line.empty()||line=="0"){
            if(batch)output.flush();
            if(!active.empty()){
                if(leave(false))active.clear();
                if(remote.cancelled())return cancel();
            }
            else if(!batch)return SessionExit::done;
            else if(restart_allowed){restart_allowed=false;return SessionExit::restart;}
            continue;
        }
        try{
            if(active.empty()){
                if(!decimal(line)||line.find_first_not_of('0')==line.npos)continue;
                if(batch)output.flush();
                remote.request('S',line,{},[&](char,std::string_view body){
                    if(body.empty()||body.front()!='S')throw std::runtime_error("invalid console selection");
                    body.remove_prefix(1);
                    width=worker_number(worker::field(body));
                    const auto bytes=worker_number(worker::field(body));
                    const auto time=worker_duration(worker::field(body));
                    active=worker::field(body);
                    worker::complete(body);
                    if(tty)history.pid(active);
                    restart_allowed=true;
                    metrics(output,bytes,time);
                    if(batch)output.flush();
                });
            }else{
                bool ran=false;
                const bool completed=remote.request('E',line,active,[&](char type,std::string_view body){
                    echo_once();
                    read_result(ran,type,body);
                });
                if(completed)echo_once();
                if(ran){
                    if(!completed&&!batch)metrics(output,0);
                    if(tty)history.state(line);
                }
                if(batch)output.flush();
            }
        }catch(const std::exception& error){
            if(remote.cancelled())return cancel();
            echo_once();
            if(batch)output.flush();
            std::cerr<<error.what()<<'\n';
        }
        if(remote.cancelled())return cancel();
    }
}

inline int run_recovered(const char* executable,const std::string& path,bool tty,BatchInput* batch=nullptr,
                         Mode mode=Mode::canonical){
    bool restart_allowed=true;
    for(;;){
        const auto status=run_remote_session(executable,path,tty,batch,restart_allowed,mode);
        if(status==SessionExit::cancelled)return 130;
        if(status!=SessionExit::restart)return status==SessionExit::done?0:1;
        std::cout<<"> console.exe";
        if(mode!=Mode::canonical)std::cout<<' '<<mode_option(mode);
        if(!path.empty()){
            std::cout<<" --db ";
            if(path.find_first_of(whitespace)==path.npos)std::cout<<path;
            else std::cout<<'"'<<path<<'"';
        }
        std::cout<<'\n'<<std::flush;
    }
}

}
#endif
