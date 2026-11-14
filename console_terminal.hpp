#ifndef PID_CONSOLE_TERMINAL_HPP
#define PID_CONSOLE_TERMINAL_HPP

#include <cstddef>
#include <cstdio>
#include <iostream>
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
#include <atomic>
#include <conio.h>
#include <io.h>
#else
#include <csignal>
#include <poll.h>
#include <termios.h>
#include <unistd.h>
#endif

namespace d0::console {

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
inline volatile std::sig_atomic_t sweep_interrupted=0;
inline void interrupt_sweep(int){sweep_interrupted=1;}

class SweepSignal {
    using Handler=void(*)(int);
    Handler previous;
public:
    SweepSignal(){sweep_interrupted=0;previous=std::signal(SIGINT,interrupt_sweep);}
    ~SweepSignal(){if(previous!=SIG_ERR)std::signal(SIGINT,previous);}
    bool stopped()const{return sweep_interrupted!=0;}
};
#endif

enum Key { input_end=-1,up=-2,down=-3,left=-4,right=-5,erase=-6,home=-7,last=-8 };

#ifndef _WIN32
class TerminalMode {
    termios previous{};
public:
    bool active=false;
    TerminalMode(){
        if(tcgetattr(STDIN_FILENO,&previous)!=0)return;
        auto mode=previous;
        mode.c_lflag&=static_cast<tcflag_t>(~(ICANON|ECHO|ISIG));
        mode.c_cc[VMIN]=1;
        mode.c_cc[VTIME]=0;
        active=tcsetattr(STDIN_FILENO,TCSANOW,&mode)==0;
    }
    ~TerminalMode(){if(active)tcsetattr(STDIN_FILENO,TCSANOW,&previous);}
};

inline int terminal_byte(){
    unsigned char byte=0;
    return read(STDIN_FILENO,&byte,1)==1?byte:input_end;
}

inline int escape_byte(){
    pollfd pending{STDIN_FILENO,POLLIN,0};
    return poll(&pending,1,30)>0?terminal_byte():input_end;
}
#endif

inline int terminal_key(){
#ifdef _WIN32
    const auto key=_getwch();
    if(key!=0&&key!=224)return key;
    switch(_getwch()){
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
    const auto prefix=escape_byte();
    if(prefix!='['&&prefix!='O')return 0;
    switch(escape_byte()){
        case 'A':return up;
        case 'B':return down;
        case 'D':return left;
        case 'C':return right;
        case 'H':return home;
        case 'F':return last;
        case '3':return escape_byte()=='~'?erase:0;
        default:return 0;
    }
#endif
}

inline std::optional<std::string> read_line(const std::string& prompt,
        const std::vector<const std::string*>& history,bool tty){
    std::cout<<prompt<<std::flush;
    std::string line;
#ifndef _WIN32
    std::optional<TerminalMode> mode;
    if(tty){mode.emplace();tty=mode->active;}
#endif
    if(!tty){
        if(std::getline(std::cin,line))return line;
        return std::nullopt;
    }
    std::string draft;
    auto selection=history.size();
    std::size_t cursor=0,displayed=0;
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
            std::cout<<'\n';return line;
        }
        if(key==3||key==21){
            line.clear();draft.clear();cursor=0;selection=history.size();refresh();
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
