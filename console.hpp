#ifndef PID_CONSOLE_HPP
#define PID_CONSOLE_HPP

#include "d0.hpp"
#include "console_terminal.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <chrono>
#include <deque>
#include <iomanip>
#include <istream>
#include <string_view>
#include <utility>

namespace d0::console {

constexpr std::string_view whitespace=" \t\r\n\f\v";

inline std::string_view trim(std::string_view input){
    const auto first=input.find_first_not_of(whitespace);
    if(first==input.npos)return {};
    return input.substr(first,input.find_last_not_of(whitespace)-first+1);
}

inline bool decimal(std::string_view token){
    return !token.empty()&&std::all_of(token.begin(),token.end(),[](char c){return c>='0'&&c<='9';});
}

struct Input {
    Vector values;
    std::vector<bool> marked;
    Z upper;
    std::size_t sweep;
    explicit Input(std::size_t width):values(width),marked(width),sweep(width){}
};

inline std::optional<Input> parse_input(std::string_view line,std::size_t width){
    Input input(width);
    for(std::size_t i=0;!line.empty();++i){
        if(i==width)return std::nullopt;
        const auto separator=line.find_first_of(whitespace);
        auto token=line.substr(0,separator);
        line=separator==line.npos?std::string_view{}:trim(line.substr(separator));
        if(token.front()=='('&&token.back()==')'){
            if(token.size()<=2)return std::nullopt;
            input.marked[i]=true;
            token=token.substr(1,token.size()-2);
        }
        const auto hyphen=token.find('-');
        const auto lower=token.substr(0,hyphen);
        if(!decimal(lower))return std::nullopt;
        input.values[i]=Z(std::string(lower));
        if(hyphen!=token.npos){
            const auto upper=token.substr(hyphen+1);
            if(input.sweep!=width||!decimal(upper))return std::nullopt;
            input.upper=Z(std::string(upper));
            if(mpz_cmp(input.values[i].v,input.upper.v)>0)return std::nullopt;
            input.sweep=i;
        }
    }
    if(mpz_sgn(input.upper.v)==0&&std::none_of(input.values.begin(),input.values.end(),
                                    [](const Z& z){return mpz_sgn(z.v)!=0;}))return std::nullopt;
    return input;
}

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

inline void print_state(const Vector& values,const std::vector<bool>& marked,BatchOutput& output){
    std::size_t remaining=numeric_limit::console_bits;
    for(const auto& value:values){
        const auto bits=mpz_sizeinbase(value.v,2);
        if(bits>remaining)numeric_limit::exceeded();
        remaining-=bits;
    }
    for(std::size_t i=0;i<values.size();++i){
        if(i)std::cout<<' ';
        if(marked[i])std::cout<<'(';
        std::cout<<values[i].str();
        if(marked[i])std::cout<<')';
    }
    std::cout<<'\n';
    output.line();
}

inline bool evaluate(Engine& engine,const Analysis& analysis,Input& input,std::size_t& retained,BatchOutput& output){
    Clock::duration elapsed{};
    const Z one(1ul);
    const bool sweep=input.sweep<input.values.size();
    SweepSignal signal;
    const numeric_limit::Scope limit(numeric_limit::console_bits);
    bool ran=false;
    if(sweep&&mpz_sgn(input.values[input.sweep].v)==0&&
       std::none_of(input.values.begin(),input.values.end(),[](const Z& z){return mpz_sgn(z.v)!=0;}))
        mpz_set_ui(input.values[input.sweep].v,1);
    while(!signal.stopped()){
        const auto start=Clock::now();
        const auto result=engine.apply_analyzed(analysis.id,input.values,one.v);
        elapsed+=Clock::now()-start;
        print_state(result,input.marked,output);
        ran=true;
        if(!sweep||mpz_cmp(input.values[input.sweep].v,input.upper.v)>=0)break;
        mpz_add_ui(input.values[input.sweep].v,input.values[input.sweep].v,1);
    }
    if(ran)metrics(output,growth(engine,retained),elapsed);
    if(output.enabled)output.flush();
    return ran;
}

inline bool checkpoint(Engine& engine,const std::string& path,const ProgramRequest& request,
                       BatchOutput& output,SqliteWindow* window=nullptr,bool final=false){
    if(path.empty()){metrics(output,0);if(output.enabled)output.flush();return true;}
    try{
        const auto start=Clock::now();
        const auto bytes=engine.checkpoint_console(path,request,window);
        if(window)window->finish_batch_pid(final);
        metrics(output,bytes,Clock::now()-start);
        if(output.enabled)output.flush();
        return true;
    }catch(const std::exception& error){
        std::cerr<<"SQLite: "<<error.what()<<'\n';return false;
    }
}

struct BatchInput {
    std::istream& stream;
    bool first_line=true;

    std::optional<std::string> read(const std::string& prompt,BatchOutput& output){
        std::string line;
        if(!std::getline(stream,line))return std::nullopt;
        if(first_line){
            first_line=false;
            if(line.compare(0,3,"\xef\xbb\xbf")==0){
                line.erase(0,3);
                if(line.empty()&&stream.eof())return std::nullopt;
            }
        }
        if(!line.empty()&&line.back()=='\r')line.pop_back();
        std::cout<<prompt<<line<<'\n';
        output.line();
        return line;
    }
};

enum class SessionExit {done,failed,restart};

inline SessionExit run_session(const std::string& path,bool tty,BatchInput* batch,bool& restart_allowed,
                               SqliteWindow* window){
    Engine engine;
    engine.track_console_cache(!path.empty());
    auto retained=engine.console_retained_bytes();
    History history;
    std::string program;
    ProgramRequest request;
    Analysis analysis;
    BatchOutput output(batch!=nullptr);
    const auto save=[&](bool final=false){
        return checkpoint(engine,path,request,output,window,final);
    };
    for(;;){
        const auto prompt=program.empty()?"0> ":std::to_string(analysis.width)+"> ";
        const auto input=batch?batch->read(prompt,output):
            read_line(prompt,tty?history.lines(program.empty()):std::vector<const std::string*>{},tty);
        if(!input){
            if(batch&&(batch->stream.bad()||!batch->stream.eof())){
                output.flush();
                if(!program.empty())save(true);
                output.flush();
                std::cerr<<"Cannot read batch file\n";
                return SessionExit::failed;
            }
            if(batch){std::cout<<prompt<<'\n';output.flush();}
            if(!program.empty()){
                if(!save(true))return SessionExit::failed;
                if(batch){std::cout<<"0> \n";output.flush();}
            }
            return SessionExit::done;
        }
        const auto text=trim(*input);
        if(text.empty()||text=="0"){
            if(batch)output.flush();
            if(!program.empty()){
                if(save())program.clear();
            }else if(!batch)return SessionExit::done;
            else if(restart_allowed){
                restart_allowed=false;
                return SessionExit::restart;
            }
            continue;
        }
        try{
            if(program.empty()){
                if(!decimal(text))continue;
                Z pid{std::string(text)};
                if(mpz_sgn(pid.v)==0)continue;
                if(batch)output.flush();
                ResolveSource source;
                const auto start=Clock::now();
                analysis=engine.resolve(pid.v,nullptr,path,true,&source,window);
                const auto elapsed=Clock::now()-start;
                const auto bytes=source==ResolveSource::ram?0:growth(engine,retained);
                request.pid=std::move(pid);
                program=request.pid.str();
                history.pid(program);
                restart_allowed=true;
                metrics(output,bytes,elapsed);
                if(batch)output.flush();
            }else if(auto entry=parse_input(text,analysis.width)){
                if(evaluate(engine,analysis,*entry,retained,output))history.state(text);
            }
        }catch(const std::exception& error){
            if(batch)output.flush();
            try{retained=engine.console_retained_bytes();}catch(const std::bad_alloc&){}
            if(program.empty()&&!path.empty())std::cerr<<"SQLite: ";
            std::cerr<<error.what()<<'\n';
        }
    }
}

inline int run(const std::string& path,bool tty,BatchInput* batch=nullptr){
    bool restart_allowed=true;
    for(;;){
        std::optional<SqliteWindow> window;
        if(batch&&!path.empty())window.emplace(path);
        const auto status=run_session(path,tty,batch,restart_allowed,window?&*window:nullptr);
        if(window){
            try{window->close();}
            catch(const std::exception& error){std::cerr<<"SQLite: "<<error.what()<<'\n';return 1;}
        }
        if(status!=SessionExit::restart)return status==SessionExit::done?0:1;
        std::cout<<"> console.exe";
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
