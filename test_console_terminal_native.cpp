#include "console_terminal.hpp"

#ifndef _WIN32
namespace {
volatile std::sig_atomic_t delivered=0;

void observe_signal(int){
    delivered=1;
    const int saved_errno=errno;
    const char marker='!';
    static_cast<void>(write(STDOUT_FILENO,&marker,1));
    errno=saved_errno;
}
}
#endif

int main(int argc,char** argv) {
    if(argc>1&&std::string(argv[1])=="--frames"){
        bool oversized=false,discard=false;
        std::string line;
        while(d0::console::read_framed_line(std::cin,line,oversized,discard,8))
            std::cout<<(oversized?"rejected":line)<<std::endl;
        return 0;
    }
#ifndef _WIN32
    struct sigaction action{};
    action.sa_handler=observe_signal;
    sigemptyset(&action.sa_mask);
    // A non-restarting handler makes the test actually interrupt a system call.
    if(sigaction(SIGWINCH,&action,nullptr)!=0||sigaction(SIGINT,&action,nullptr)!=0)return 2;
    const std::string recalled="history";
    const auto line=d0::console::read_line("test> ",{&recalled},true);
    if(!line)return 0;
    {
        d0::console::SweepSignal sweep;
        raise(SIGINT);
        if(sweep.stopped())return 3;
    }
    std::cout<<"line="<<*line<<", delivered="<<delivered<<'\n';
#endif
    return 0;
}
