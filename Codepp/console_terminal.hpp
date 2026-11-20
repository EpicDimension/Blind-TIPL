#ifndef PID_CONSOLE_TERMINAL_HPP
#define PID_CONSOLE_TERMINAL_HPP

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdio>
#include <cwchar>
#include <iostream>
#include <limits>
#include <optional>
#include <string>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <conio.h>
#include <io.h>
#else
#include <cerrno>
#include <chrono>
#include <csignal>
#include <poll.h>
#include <system_error>
#include <termios.h>
#include <unistd.h>
#endif

namespace d0::console {

inline constexpr std::size_t line_limit=4u<<20;

inline void discard_framed_tail(std::istream& stream,bool& discard){
    if(discard){
        discard=false;
        stream.ignore(std::numeric_limits<std::streamsize>::max(),'\n');
    }
}

inline bool read_framed_line(std::istream& stream,std::string& line,bool& oversized,
                             bool& discard,std::size_t limit){
    std::array<char,4096> chunk;
    line.clear();
    oversized=false;
    discard_framed_tail(stream,discard);
    if(!stream.good())return false;
    for(;;){
        // getline may look one byte past a full buffer. Near the limit use
        // get so the first excess byte suffices to reject an open pipe.
        if(limit-line.size()<chunk.size()-1){
            auto ch=stream.get();
            while(ch!=std::char_traits<char>::eof()&&ch!='\n'){
                if(line.size()==limit){
                    discard=oversized=true;
                    std::string{}.swap(line);
                    return true;
                }
                line.push_back(static_cast<char>(ch));
                ch=stream.get();
            }
            return ch=='\n'||(!stream.bad()&&!line.empty());
        }
        stream.getline(chunk.data(),static_cast<std::streamsize>(chunk.size()));
        if(stream.bad())return false;
        const auto count=stream.gcount();
        const bool more=stream.fail()&&!stream.eof();
        const auto size=static_cast<std::size_t>(count-(count&&!more&&!stream.eof()));
        line.append(chunk.data(),size);
        if(!more)return count||!line.empty();
        stream.clear();
    }
}

inline bool terminal(){
#ifdef _WIN32
    return _isatty(_fileno(stdin))&&_isatty(_fileno(stdout));
#else
    return isatty(STDIN_FILENO)&&isatty(STDOUT_FILENO);
#endif
}

#ifdef _WIN32
inline std::atomic<bool> sweep_interrupted{false};
inline BOOL WINAPI interrupt_sweep(DWORD event){
    if(event!=CTRL_C_EVENT&&event!=CTRL_BREAK_EVENT)return FALSE;
    sweep_interrupted.store(true,std::memory_order_relaxed);
    return TRUE;
}

class SweepSignal {
    HANDLE input=GetStdHandle(STD_INPUT_HANDLE);
    DWORD mode=0;
    bool installed=false,changed=false;
public:
    SweepSignal(){
        sweep_interrupted.store(false,std::memory_order_relaxed);
        installed=SetConsoleCtrlHandler(interrupt_sweep,TRUE)!=0;
        if(installed){
            SetConsoleCtrlHandler(nullptr,FALSE);
            changed=GetConsoleMode(input,&mode)&&!(mode&ENABLE_PROCESSED_INPUT)&&
                    SetConsoleMode(input,mode|ENABLE_PROCESSED_INPUT);
        }
    }
    ~SweepSignal(){
        if(changed)SetConsoleMode(input,mode);
        if(installed)SetConsoleCtrlHandler(interrupt_sweep,FALSE);
    }
    bool stopped()const{return sweep_interrupted.load(std::memory_order_relaxed);}
};
#else
inline std::atomic<bool> sweep_interrupted{false};
static_assert(decltype(sweep_interrupted)::is_always_lock_free);
inline void interrupt_sweep(int){sweep_interrupted.store(true,std::memory_order_relaxed);}

class SweepSignal {
    struct sigaction previous{};
    bool installed=false;
public:
    SweepSignal(){
        sweep_interrupted.store(false,std::memory_order_relaxed);
        if(sigaction(SIGINT,nullptr,&previous)!=0||previous.sa_handler!=SIG_DFL)return;
        struct sigaction action{};
        action.sa_handler=interrupt_sweep;
        action.sa_flags=SA_RESTART;
        sigemptyset(&action.sa_mask);
        installed=sigaction(SIGINT,&action,nullptr)==0;
    }
    ~SweepSignal(){if(installed)sigaction(SIGINT,&previous,nullptr);}
    bool stopped()const{return sweep_interrupted.load(std::memory_order_relaxed);}
};
#endif

enum Key { input_end=-1,up=-2,down=-3,left=-4,right=-5,erase=-6,home=-7,last=-8,input_wait=-9 };

#ifndef _WIN32
inline constexpr std::array terminal_signals{SIGHUP,SIGINT,SIGQUIT,SIGTERM};
inline termios saved_termios{};

inline bool set_terminal_mode(const termios& mode){
    int result;
    do { result=tcsetattr(STDIN_FILENO,TCSANOW,&mode); } while(result<0&&errno==EINTR);
    return result==0;
}

inline void restore_terminal_and_terminate(int signal){
    // The saved mode is stable while these handlers are installed.
    // POSIX allows tcsetattr and raise in a signal handler.
    const int saved_errno=errno;
    set_terminal_mode(saved_termios);
    raise(signal); // SA_RESETHAND has restored the original default disposition.
    errno=saved_errno;
}

class TerminalMode {
    std::array<struct sigaction,terminal_signals.size()> previous{};
    std::array<bool,terminal_signals.size()> installed{};

    void restore_signals(){
        for(std::size_t i=0;i<terminal_signals.size();++i){
            if(installed[i])sigaction(terminal_signals[i],&previous[i],nullptr);
        }
    }

public:
    bool active=false;
    TerminalMode(){
        int result;
        do { result=tcgetattr(STDIN_FILENO,&saved_termios); } while(result<0&&errno==EINTR);
        if(result!=0)return;
        struct sigaction action{};
        action.sa_handler=restore_terminal_and_terminate;
        action.sa_flags=SA_RESETHAND;
        sigemptyset(&action.sa_mask);
        for(int signal:terminal_signals)sigaddset(&action.sa_mask,signal);
        for(std::size_t i=0;i<terminal_signals.size();++i){
            auto signal=terminal_signals[i];
            if(sigaction(signal,nullptr,&previous[i])!=0){
                restore_signals();
                return;
            }
            if(previous[i].sa_handler!=SIG_DFL)continue;
            if(sigaction(signal,&action,nullptr)!=0){
                restore_signals();
                return;
            }
            installed[i]=true;
        }
        auto mode=saved_termios;
        mode.c_lflag&=static_cast<tcflag_t>(~(ICANON|ECHO|ISIG));
        mode.c_cc[VMIN]=1;
        mode.c_cc[VTIME]=0;
        active=set_terminal_mode(mode);
        if(!active)restore_signals();
    }
    ~TerminalMode(){
        if(active){
            set_terminal_mode(saved_termios);
            restore_signals();
        }
    }
    TerminalMode(const TerminalMode&)=delete;
    TerminalMode& operator=(const TerminalMode&)=delete;
};

inline int terminal_byte(bool escape=false){
    using Clock=std::chrono::steady_clock;
    using Milliseconds=std::chrono::milliseconds;
    const auto deadline=escape?Clock::now()+Milliseconds(30):Clock::time_point{};
    for(;;){
        int timeout=-1;
        if(escape){
            const auto left=std::chrono::ceil<Milliseconds>(deadline-Clock::now()).count();
            if(left<=0)return input_wait;
            timeout=static_cast<int>(left);
        }
        pollfd pending{STDIN_FILENO,POLLIN,0};
        const auto ready=poll(&pending,1,timeout);
        if(ready<0){
            if(errno==EINTR)continue;
            throw std::system_error(errno,std::generic_category(),"poll terminal");
        }
        if(!ready)return input_wait;
        unsigned char byte=0;
        const auto count=read(STDIN_FILENO,&byte,1);
        if(count==1)return byte;
        if(!count||(errno==EIO&&(pending.revents&POLLHUP)))return input_end;
        if(errno!=EINTR&&errno!=EAGAIN&&errno!=EWOULDBLOCK)
            throw std::system_error(errno,std::generic_category(),"read terminal");
    }
}
#endif

inline int terminal_key(){
#ifdef _WIN32
    const auto key=_getwch();
    if(key==WEOF)return input_end;
    if(key!=0&&key!=224)return key;
    switch(_getwch()){
        case WEOF:return input_end;
        case 72:return up;
        case 80:return down;
        case 75:return left;
        case 77:return right;
        case 83:return erase;
        case 71:return home;
        case 79:return last;
        default:return 0;
    }
#else
    const auto key=terminal_byte();
    if(key!=27)return key;
    const auto prefix=terminal_byte(true);
    if(prefix==input_end)return input_end;
    if(prefix!='['&&prefix!='O')return 0;
    switch(terminal_byte(true)){
        case input_end:return input_end;
        case 'A':return up;
        case 'B':return down;
        case 'D':return left;
        case 'C':return right;
        case 'H':return home;
        case 'F':return last;
        case '3':{
            const auto suffix=terminal_byte(true);
            return suffix==input_end?input_end:suffix=='~'?erase:0;
        }
        default:return 0;
    }
#endif
}

inline std::optional<std::string> read_line(const std::string& prompt,
        const std::vector<const std::string*>& history,bool tty){
    std::string line;
#ifndef _WIN32
    std::optional<TerminalMode> mode;
    if(tty){mode.emplace();tty=mode->active;}
#endif
    std::cout<<prompt<<std::flush;
    if(!tty){
        bool oversized=false,discard=false;
        while(read_framed_line(std::cin,line,oversized,discard,line_limit+1)){
            if(oversized)continue;
            if(!line.empty()&&line.back()=='\r')line.pop_back();
            if(line.size()<=line_limit)return line;
        }
        return std::nullopt;
    }
    std::string draft;
    auto selection=history.size();
    std::size_t cursor=0,displayed=0;
    bool oversized=false;
    const auto refresh=[&]{
        std::cout<<'\r'<<prompt<<line;
        const auto extra=displayed>line.size()?displayed-line.size():0;
        if(extra)std::cout<<std::string(extra,' ');
        std::cout<<std::string(line.size()+extra-cursor,'\b')<<std::flush;
        displayed=line.size();
    };
    for(;;){
        const auto key=terminal_key();
        if(key==input_end||key==4||key==26){
            std::cout<<'\n';return std::nullopt;
        }
        if(key=='\r'||key=='\n'){
            std::cout<<'\n';
            if(!oversized)return line;
            line.clear();draft.clear();cursor=0;selection=history.size();displayed=0;
            oversized=false;
            std::cout<<prompt<<std::flush;
            continue;
        }
        if(key==3||key==21){
            line.clear();draft.clear();cursor=0;selection=history.size();oversized=false;refresh();
        }else if(oversized){
            continue;
        }else if(key==up&&selection){
            if(selection==history.size())draft=line;
            line=*history[--selection];cursor=line.size();refresh();
        }else if(key==down&&selection<history.size()){
            ++selection;line=selection<history.size()?*history[selection]:draft;
            cursor=line.size();refresh();
        }else if(key==left&&cursor){
            --cursor;std::cout<<'\b'<<std::flush;
        }else if(key==right&&cursor<line.size()){
            std::cout<<line[cursor++]<<std::flush;
        }else if(key==home||key==1){
            cursor=0;refresh();
        }else if(key==last||key==5){
            cursor=line.size();refresh();
        }else if((key==8||key==127)&&cursor){
            line.erase(--cursor,1);refresh();
        }else if(key==erase&&cursor<line.size()){
            line.erase(cursor,1);refresh();
        }else if((key>=32&&key<127)||key=='\t'){
            if(line.size()==line_limit){
                oversized=true;
                continue;
            }
            const auto character=key=='\t'?' ':static_cast<char>(key);
            line.insert(line.begin()+static_cast<std::ptrdiff_t>(cursor++),character);
            if(cursor==line.size()){
                ++displayed;std::cout<<character<<std::flush;
            }else refresh();
        }
    }
}

}
#endif
