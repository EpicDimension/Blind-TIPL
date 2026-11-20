#ifndef PID_WORKER_PROCESS_HPP
#define PID_WORKER_PROCESS_HPP

#include "console_terminal.hpp"
#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <vector>
#ifdef _WIN32
#include <fcntl.h>
#else
#include <fcntl.h>
#include <spawn.h>
#include <sys/resource.h>
#include <sys/wait.h>
#ifdef __linux__
#include <sys/prctl.h>
#include <sys/syscall.h>
#endif
extern char** environ;
#endif
#include <gmp.h>

namespace d0::worker {

inline constexpr std::size_t journal_limit = 64u << 20;
inline constexpr std::size_t frame_limit = 128u << 20;
inline constexpr std::size_t block_lines = 32;
inline constexpr std::size_t block_bytes = 1u << 20;
inline constexpr int allocation_exit = 71;
inline constexpr int interrupted_exit = 72;

[[noreturn]] inline void allocation_failed() noexcept { std::_Exit(allocation_exit); }
inline bool test_fail_allocation = false;
inline void* allocate(std::size_t size) {
    if (!test_fail_allocation) if (auto* p = std::malloc(size ? size : 1)) return p;
    allocation_failed();
}
inline void* reallocate(void* ptr, std::size_t, std::size_t size) {
    if (!test_fail_allocation) if (auto* p = std::realloc(ptr,size ? size : 1)) return p;
    allocation_failed();
}
inline void release(void* ptr, std::size_t) { std::free(ptr); }

#if defined(__SANITIZE_ADDRESS__)
inline constexpr bool address_sanitized = true;
#elif defined(__has_feature)
inline constexpr bool address_sanitized = __has_feature(address_sanitizer);
#else
inline constexpr bool address_sanitized = false;
#endif

inline std::size_t memory_limit() {
    constexpr std::size_t mib = std::size_t{1} << 20;
    const auto* value = std::getenv("PID_WORKER_MEMORY_MB");
    if (!value) {
        const auto* profile = std::getenv("PID_TEST_SANITIZED");
        return address_sanitized || (profile && std::string_view(profile) == "1") ? 0 : 1024 * mib;
    }
    const std::string_view text(value);
    std::size_t count = 0;
    const auto result = std::from_chars(text.data(),text.data()+text.size(),count);
    if (result.ec != std::errc{} || result.ptr != text.data()+text.size() ||
        count > std::numeric_limits<std::size_t>::max()/mib)
        throw std::invalid_argument("invalid PID_WORKER_MEMORY_MB");
    return count*mib;
}

inline void prepare_process() {
#ifdef _WIN32
    _setmode(_fileno(stdin),_O_BINARY);
    _setmode(_fileno(stdout),_O_BINARY);
#else
    std::signal(SIGINT,SIG_IGN);
    const auto bytes = memory_limit();
    if (bytes) {
        rlimit limits{};
        if (getrlimit(RLIMIT_AS,&limits) != 0) throw std::runtime_error("cannot read worker memory limit");
        if (limits.rlim_cur == RLIM_INFINITY || bytes < limits.rlim_cur) {
            limits.rlim_cur = static_cast<rlim_t>(bytes);
            if (setrlimit(RLIMIT_AS,&limits) != 0) throw std::runtime_error("cannot set worker memory limit");
        }
    }
#endif
    mp_set_memory_functions(allocate,reallocate,release);
}

inline std::array<char,4> size_bytes(std::size_t value) {
    if (value > frame_limit) throw std::length_error("worker frame limit exceeded");
    std::array<char,4> bytes{};
    for (std::size_t i=0;i<bytes.size();++i) bytes[i]=static_cast<char>((value>>(8*i))&255u);
    return bytes;
}
inline std::size_t read_size(const char* bytes) {
    std::size_t size=0;
    for (std::size_t i=0;i<4;++i) size|=std::size_t(static_cast<unsigned char>(bytes[i]))<<(8*i);
    if (size>frame_limit) throw std::length_error("worker frame limit exceeded");
    return size;
}
inline void write_frame(std::ostream& destination,std::string_view data) {
    const auto bytes=size_bytes(data.size());
    destination.write(bytes.data(),bytes.size());
    destination.write(data.data(),static_cast<std::streamsize>(data.size()));
    destination.flush();
}
inline bool read_frame(std::istream& source,std::string& data) {
    std::array<char,4> bytes{};
    if (!source.read(bytes.data(),bytes.size())) return false;
    data.resize(read_size(bytes.data()));
    return static_cast<bool>(source.read(data.data(),static_cast<std::streamsize>(data.size())));
}

class Lost : public std::runtime_error {
public:
    explicit Lost(int code) : std::runtime_error(
        code==allocation_exit ? "GMP worker ran out of memory" :
        code==interrupted_exit ? "GMP worker interrupted" : "GMP worker exited before confirming the request") {}
};

class RecoveryLimit : public std::length_error {
public:
    enum Kind { journal, identifiers };
    const Kind kind;
    explicit RecoveryLimit(Kind limit) : std::length_error(limit==journal ?
        "GMP recovery journal is full" : "GMP recovery identifier limit exceeded"),kind(limit){}
    std::string_view code()const noexcept{
        return kind==journal?"recovery_journal_full":"recovery_identifier_limit";
    }
};

inline bool failure_at(std::string_view request,std::string_view boundary){
    const auto* match=std::getenv("PID_TEST_WORKER_REQUEST");
    const auto* point=std::getenv("PID_TEST_WORKER_BOUNDARY");
    return match&&point&&request==match&&boundary==point;
}

inline void inject_failure(std::string_view request,std::string_view boundary){
    if(!failure_at(request,boundary))return;
    test_fail_allocation=true;
    mpz_t value;
    mpz_init2(value,128);
    mpz_clear(value);
}

#ifdef _WIN32
class Handle {
    HANDLE value=nullptr;
public:
    Handle()=default;
    explicit Handle(HANDLE handle):value(handle){}
    ~Handle(){reset();}
    Handle(const Handle&)=delete;
    Handle& operator=(const Handle&)=delete;
    HANDLE get()const{return value;}
    bool valid()const{return value&&value!=INVALID_HANDLE_VALUE;}
    HANDLE release(){const auto handle=value;value=nullptr;return handle;}
    void reset(HANDLE handle=nullptr){if(valid())CloseHandle(value);value=handle;}
    HANDLE* out(){return &value;}
};

inline std::string utf8(const wchar_t* text) {
    const auto count=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,text,-1,nullptr,0,nullptr,nullptr);
    if(!count)throw std::invalid_argument("invalid UTF-16 argument");
    std::string out(static_cast<std::size_t>(count),'\0');
    if(!WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,text,-1,out.data(),count,nullptr,nullptr))
        throw std::invalid_argument("invalid UTF-16 argument");
    out.pop_back();
    return out;
}
#else
class Descriptor {
    int value=-1;
public:
    Descriptor()=default;
    explicit Descriptor(int fd):value(fd){}
    ~Descriptor(){reset();}
    Descriptor(const Descriptor&)=delete;
    Descriptor& operator=(const Descriptor&)=delete;
    int get()const{return value;}
    int release(){const int fd=value;value=-1;return fd;}
    void reset(int fd=-1){if(value>=0)::close(value);value=fd;}
};

inline void worker_pipe(Descriptor& reader,Descriptor& writer){
    int ends[2];
#ifdef __linux__
    if(::pipe2(ends,O_CLOEXEC)!=0)throw std::runtime_error("cannot create worker pipe");
#else
    if(::pipe(ends)!=0)throw std::runtime_error("cannot create worker pipe");
#endif
    reader.reset(ends[0]);writer.reset(ends[1]);
    for(auto* end:{&reader,&writer}){
        if(end->get()<=STDERR_FILENO){
            // A closed standard stream can otherwise alias a source of dup2.
            const int fd=fcntl(end->get(),F_DUPFD_CLOEXEC,STDERR_FILENO+1);
            if(fd<0)throw std::runtime_error("cannot place worker pipe");
            end->reset(fd);
        }
#ifndef __linux__
        else if(fcntl(end->get(),F_SETFD,FD_CLOEXEC)<0)
            throw std::runtime_error("cannot protect worker pipe");
#endif
    }
}

#ifdef __linux__
inline bool close_worker_fds(){
#ifdef SYS_close_range
    if(::syscall(SYS_close_range,3u,~0u,0u)==0)return true;
#endif
    // Older Linux kernels and some syscall filters require the procfs path.
    // Scan the child's own table without libc directory allocation after fork.
    const int directory=::open("/proc/self/fd",O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    if(directory<0)return false;
    struct Entry {
        std::uint64_t inode;
        std::int64_t offset;
        unsigned short length;
        unsigned char type;
        char name[1];
    };
    std::array<char,1024> entries;
    long n;
    do{
        n=::syscall(SYS_getdents64,directory,entries.data(),entries.size());
        for(long i=0;i<n;){
            unsigned short length;
            std::memcpy(&length,entries.data()+i+offsetof(Entry,length),sizeof length);
            const char* name=entries.data()+i+offsetof(Entry,name);
            unsigned int fd=0;
            for(;*name>='0'&&*name<='9';++name)fd=10*fd+(*name-'0');
            if(fd>STDERR_FILENO&&fd!=static_cast<unsigned int>(directory))::close(static_cast<int>(fd));
            i+=length;
        }
    }while(n>0||(n<0&&errno==EINTR));
    ::close(directory);
    return n==0;
}
#endif
#endif

class Process {
#ifdef _WIN32
    Handle process, request, response, job;
#else
    pid_t process=-1;
    Descriptor request, response;
#endif
    bool fault=false;
    std::array<char,512> incoming;
    std::size_t first=0,last=0;

    const console::SweepSignal* cancellation=nullptr;
    std::mutex monitor_mutex;
    std::condition_variable monitor_wake;
    std::thread monitor;
    bool watched_child=false;

    void terminate_child() noexcept {
#ifdef _WIN32
        if(process.valid())TerminateProcess(process.get(),interrupted_exit);
#else
        if(process>=0)::kill(process,SIGKILL);
#endif
    }

    bool cancelled()const{return cancellation&&cancellation->stopped();}

    void check_cancelled(){
        if(cancelled())lost();
    }

    std::size_t pipe_io(bool write,char* data,std::size_t size) {
        check_cancelled();
        const auto count=std::min<std::size_t>(size,1u<<20);
#ifdef _WIN32
        const auto chunk=static_cast<DWORD>(count);
        DWORD got=0;
        const auto ok=write ? WriteFile(request.get(),data,chunk,&got,nullptr) :
                              ReadFile(response.get(),data,chunk,&got,nullptr);
        return ok?got:0;
#else
        ssize_t got;
        do{got=write ? ::write(request.get(),data,count) : ::read(response.get(),data,count);}
        while(got<0&&errno==EINTR);
        return got>0?static_cast<std::size_t>(got):0;
#endif
    }

    bool transfer(bool write,char* data,std::size_t size) {
        while(size){
            const auto got=pipe_io(write,data,size);
            if(!got)return false;
            data+=got;
            size-=got;
        }
        return true;
    }

#ifndef _WIN32
    static pid_t wait_child(pid_t child,int& status,int options) noexcept {
        pid_t observed;
        do{observed=::waitpid(child,&status,options);}while(observed<0&&errno==EINTR);
        return observed;
    }
#endif

    int close_process(bool kill) noexcept {
        if(cancellation){
            std::lock_guard<std::mutex> lock(monitor_mutex);
            watched_child=false;
            kill=kill||cancelled();
        }
        first=last=0;
        request.reset();response.reset();
#ifdef _WIN32
        if(!process.valid())return 0;
        if(kill)terminate_child();
        if(WaitForSingleObject(process.get(),kill?INFINITE:3000)==WAIT_TIMEOUT){
            TerminateProcess(process.get(),interrupted_exit);
            WaitForSingleObject(process.get(),INFINITE);
        }
        DWORD code=0;
        GetExitCodeProcess(process.get(),&code);
        process.reset();job.reset();
        return static_cast<int>(code);
#else
        if(process<0)return 0;
        int status=0;
        pid_t observed=0;
        if(!kill){
            const auto deadline=std::chrono::steady_clock::now()+std::chrono::seconds(3);
            do{
                observed=wait_child(process,status,WNOHANG);
                if(observed!=0)break;
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }while(std::chrono::steady_clock::now()<deadline);
        }
        if(observed==0){
            terminate_child();
            observed=wait_child(process,status,0);
        }
        process=-1;
        return observed>0&&WIFEXITED(status)?WEXITSTATUS(status):-1;
#endif
    }
    [[noreturn]] void lost() {
        // The child closed a pipe, normally as part of its exit. Do not start it
        // again until the caller decides what is safe to restore.
        const auto code=close_process(false);
        fault=true;
        throw Lost(cancelled()?interrupted_exit:code);
    }
public:
    Process()=default;
    Process(const Process&)=delete;
    Process& operator=(const Process&)=delete;
    ~Process(){end_cancellation();close_process(true);}
    bool running()const {
#ifdef _WIN32
        return process.valid();
#else
        return process>=0;
#endif
    }
    bool failed()const{return fault;}

    void watch(const console::SweepSignal& signal){
        // The signal handler only marks cancellation. This thread owns the
        // wakeup of blocked reads and writes through worker termination.
        cancellation=&signal;
        monitor=std::thread([this]{
            std::unique_lock<std::mutex> lock(monitor_mutex);
            for(;;){
                if(!cancellation)return;
                if(watched_child&&cancelled()){
                    terminate_child();
                    return;
                }
                monitor_wake.wait_for(lock,std::chrono::milliseconds(10));
            }
        });
    }

    void end_cancellation(){
        if(!monitor.joinable())return;
        {
            std::lock_guard<std::mutex> lock(monitor_mutex);
            cancellation=nullptr;
        }
        monitor_wake.notify_one();
        monitor.join();
    }

    void start(const char* executable,std::string_view mode) {
        check_cancelled();
        const auto cap=memory_limit();
#ifdef _WIN32
        (void)executable;
        std::wstring image(32768,L'\0');
        const auto count=GetModuleFileNameW(nullptr,image.data(),static_cast<DWORD>(image.size()));
        if(!count||count==image.size())throw std::runtime_error("cannot locate worker executable");
        image.resize(count);
        std::wstring command=L"\""+image+L"\" ";
        command.append(mode.begin(),mode.end());
        SECURITY_ATTRIBUTES inherit{sizeof inherit,nullptr,TRUE};
        Handle input,writer,reader,output,diagnostic;
        if(!CreatePipe(input.out(),writer.out(),&inherit,0)||
           !CreatePipe(reader.out(),output.out(),&inherit,0)||
           !SetHandleInformation(writer.get(),HANDLE_FLAG_INHERIT,0)||
           !SetHandleInformation(reader.get(),HANDLE_FLAG_INHERIT,0))
            throw std::runtime_error("cannot create worker pipes");
        const auto error=GetStdHandle(STD_ERROR_HANDLE);
        if(error&&error!=INVALID_HANDLE_VALUE)
            DuplicateHandle(GetCurrentProcess(),error,GetCurrentProcess(),diagnostic.out(),0,TRUE,DUPLICATE_SAME_ACCESS);
        if(!diagnostic.valid())diagnostic.reset(CreateFileW(L"NUL",GENERIC_WRITE,
            FILE_SHARE_READ|FILE_SHARE_WRITE,&inherit,OPEN_EXISTING,0,nullptr));
        HANDLE handles[]={input.get(),output.get(),diagnostic.get()};
        SIZE_T bytes=0;
        InitializeProcThreadAttributeList(nullptr,1,0,&bytes);
        std::vector<unsigned char> space(bytes);
        STARTUPINFOEXW info{};
        info.StartupInfo.cb=sizeof info;
        info.StartupInfo.dwFlags=STARTF_USESTDHANDLES;
        info.StartupInfo.hStdInput=input.get();
        info.StartupInfo.hStdOutput=output.get();
        info.StartupInfo.hStdError=diagnostic.get();
        info.lpAttributeList=reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(space.data());
        if(!InitializeProcThreadAttributeList(info.lpAttributeList,1,0,&bytes))
            throw std::runtime_error("cannot prepare worker handles");
        const auto launch=[&]{
            PROCESS_INFORMATION child{};
            // A pipe-only supervisor already detached from a console should
            // not allocate a second console host for its GMP worker.
            const DWORD console=GetConsoleCP()?CREATE_NO_WINDOW:DETACHED_PROCESS;
            if(!UpdateProcThreadAttribute(info.lpAttributeList,0,PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                          handles,sizeof handles,nullptr,nullptr)||
               !CreateProcessW(image.c_str(),command.data(),nullptr,nullptr,TRUE,
                    EXTENDED_STARTUPINFO_PRESENT|console|CREATE_SUSPENDED,
                    nullptr,nullptr,&info.StartupInfo,&child))
                throw std::runtime_error("cannot start GMP worker");
            Handle thread(child.hThread);
            process.reset(child.hProcess);
            job.reset(CreateJobObjectW(nullptr,nullptr));
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
            limits.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if(cap){
                limits.BasicLimitInformation.LimitFlags|=JOB_OBJECT_LIMIT_PROCESS_MEMORY;
                limits.ProcessMemoryLimit=cap;
            }
            if(!job.valid()||!SetInformationJobObject(job.get(),JobObjectExtendedLimitInformation,&limits,sizeof limits)||
               !AssignProcessToJobObject(job.get(),process.get())){
                job.reset();
                if(cap){close_process(true);throw std::runtime_error("cannot limit GMP worker memory");}
            }
            if(ResumeThread(thread.get())==static_cast<DWORD>(-1)){
                close_process(true);throw std::runtime_error("cannot resume GMP worker");
            }
        };
        try{launch();}catch(...){DeleteProcThreadAttributeList(info.lpAttributeList);throw;}
        DeleteProcThreadAttributeList(info.lpAttributeList);
        request.reset(writer.release());response.reset(reader.release());
#else
        (void)cap;
        Descriptor input,writer,reader,output;
        worker_pipe(input,writer);
        worker_pipe(reader,output);
        std::string mode_arg(mode);
        char* arguments[]={const_cast<char*>(executable),mode_arg.data(),nullptr};
#ifdef __linux__
        const auto owner=::getpid();
        const auto child=::fork();
        if(child<0)throw std::runtime_error("cannot start GMP worker");
        if(child==0){
            if(::prctl(PR_SET_PDEATHSIG,static_cast<unsigned long>(SIGKILL),0ul,0ul,0ul)!=0||
               ::getppid()!=owner||
               (cancellation&&::setpgid(0,0)!=0)||
               ::dup2(input.get(),STDIN_FILENO)<0||
               ::dup2(output.get(),STDOUT_FILENO)<0||
               !close_worker_fds())::_exit(127);
            // Re-execute this image independently of argv[0], PATH and cwd.
            ::execve("/proc/self/exe",arguments,environ);
            ::_exit(127);
        }
#else
        posix_spawn_file_actions_t actions;
        if(posix_spawn_file_actions_init(&actions))throw std::runtime_error("cannot configure worker pipes");
        const auto setup=posix_spawn_file_actions_adddup2(&actions,input.get(),STDIN_FILENO)||
            posix_spawn_file_actions_adddup2(&actions,output.get(),STDOUT_FILENO);
        posix_spawnattr_t attr;
        const bool initialized=cancellation&&posix_spawnattr_init(&attr)==0;
        const bool group=!cancellation||(initialized&&posix_spawnattr_setpgroup(&attr,0)==0&&
            posix_spawnattr_setflags(&attr,POSIX_SPAWN_SETPGROUP)==0);
        pid_t child=-1;
        const auto result=setup||!group?1:posix_spawnp(&child,executable,&actions,
            initialized?&attr:nullptr,arguments,environ);
        if(initialized)posix_spawnattr_destroy(&attr);
        posix_spawn_file_actions_destroy(&actions);
        if(result)throw std::runtime_error("cannot start GMP worker");
#endif
        process=child;
        request.reset(writer.release());response.reset(reader.release());
        std::signal(SIGPIPE,SIG_IGN);
#endif
        if(cancellation){
            std::lock_guard<std::mutex> lock(monitor_mutex);
            watched_child=true;
        }
        monitor_wake.notify_one();
        fault=false;
    }

    void send(std::string_view data) {
        auto header=size_bytes(data.size());
        std::array<char,512> frame;
        if(data.size()<=frame.size()-header.size()){
            std::copy(header.begin(),header.end(),frame.begin());
            if(!data.empty())std::copy(data.begin(),data.end(),frame.begin()+header.size());
            if(!transfer(true,frame.data(),header.size()+data.size()))lost();
        }else if(!transfer(true,header.data(),header.size())||
                 !transfer(true,const_cast<char*>(data.data()),data.size())){
            lost();
        }
    }
    std::string receive() {
        check_cancelled();
        constexpr std::size_t header_size=4;
        if(last-first<header_size){
            // Read the header and small payload together. Keep a partial header
            // or bytes from the following reply in a streamed block.
            last-=first;
            if(last)std::memmove(incoming.data(),incoming.data()+first,last);
            first=0;
            while(last<header_size){
                const auto got=pipe_io(false,incoming.data()+last,incoming.size()-last);
                if(!got)lost();
                last+=got;
            }
        }
        std::string data;
        std::size_t copied;
        try{
            const auto size=read_size(incoming.data()+first);
            first+=header_size;
            if(size<=last-first){
                const auto* payload=incoming.data()+first;
                first+=size;
                return std::string(payload,size);
            }
            data.resize(size);
            copied=last-first;
            std::memcpy(data.data(),incoming.data()+first,copied);
            first=last=0;
        }
        catch(...){fault=true;close_process(true);throw;}
        if(!transfer(false,data.data()+copied,data.size()-copied))lost();
        return data;
    }
    void stop(){close_process(true);}
    void finish(){close_process(false);}
};

class Journal {
    struct Block {
        std::unique_ptr<char[]> data;
        std::size_t size, capacity;
    };

    static constexpr std::size_t block_size=64u<<10;
    std::vector<Block> blocks;
    std::size_t charged=0;

    static std::unique_ptr<char[]> allocate_block(std::size_t capacity) {
        return std::unique_ptr<char[]>(new char[capacity]);
    }

    static void copy(Block& block,std::string_view change) {
        std::memcpy(block.data.get()+block.size,change.data(),change.size());
        block.size+=change.size();
    }

public:
    static constexpr std::size_t overhead=2*sizeof(Block);
    std::size_t bytes()const{return charged;}
    std::size_t remaining()const{return journal_limit-charged;}
    bool empty()const{return blocks.empty();}
    void clear() noexcept {std::vector<Block>{}.swap(blocks);charged=0;}

    template<class Use> void replay(Use use) const {
        for(const auto& block:blocks)use(std::string_view(block.data.get(),block.size));
    }

    void append(std::string_view change,std::size_t budget=journal_limit) {
        if(change.empty())return;
        budget=std::min(budget,remaining());
        // A delta contains complete SQLite rows. Keep each delta within a
        // block and preserve order so the replay reader needs no extra index.
        if(!blocks.empty()){
            auto& last=blocks.back();
            if(change.size()<=last.capacity-last.size){
                copy(last,change);
                return;
            }
            if(last.size<block_size&&change.size()<=block_size-last.size){
                const auto wanted=last.size+change.size();
                if(wanted-last.capacity<=budget){
                    const auto capacity=last.capacity+std::min(budget,
                        std::min(block_size,std::max(wanted,2*last.capacity))-last.capacity);
                    auto data=allocate_block(capacity);
                    std::memcpy(data.get(),last.data.get(),last.size);
                    charged+=capacity-last.capacity;
                    last.data=std::move(data);
                    last.capacity=capacity;
                    copy(last,change);
                    return;
                }
            }
        }
        if(budget<overhead||change.size()>budget-overhead)
            throw RecoveryLimit(RecoveryLimit::journal);
        // Oversized deltas have their own exactly sized block. Small
        // per-PID journals start small and grow only with learned rows.
        const auto capacity=std::min(budget-overhead,std::max<std::size_t>(change.size(),256));
        Block block{allocate_block(capacity),0,capacity};
        copy(block,change);
        if(blocks.size()==blocks.capacity())blocks.reserve(std::max<std::size_t>(1,2*blocks.size()));
        blocks.push_back(std::move(block));
        charged+=capacity+overhead;
    }
};

// Type, followed by a little-endian length for each field.
inline std::string pack(char type,std::initializer_list<std::string_view> fields) {
    std::size_t size=1;
    for(const auto value:fields){
        if(value.size()>frame_limit-4||size>frame_limit-4-value.size())throw std::length_error("worker frame limit exceeded");
        size+=4+value.size();
    }
    std::string data;
    data.reserve(size);
    data.push_back(type);
    for(const auto value:fields){
        const auto bytes=size_bytes(value.size());
        data.append(bytes.data(),bytes.size());
        data.append(value.data(),value.size());
    }
    return data;
}

inline std::string_view field(std::string_view& encoded) {
    if(encoded.size()<4)throw std::runtime_error("incomplete worker frame");
    const auto size=read_size(encoded.data());
    encoded.remove_prefix(4);
    if(size>encoded.size())throw std::runtime_error("incomplete worker field");
    const auto result=encoded.substr(0,size);
    encoded.remove_prefix(size);
    return result;
}

inline void complete(std::string_view remainder) {
    if(!remainder.empty())throw std::runtime_error("extra worker fields");
}

// A block is read completely before the worker starts returning row frames.
inline std::string pack_block(std::size_t remaining,const std::vector<std::string_view>& rows,
                              std::size_t first) {
    if(first>=rows.size()||rows.size()-first>block_lines)
        throw std::length_error("worker block row limit exceeded");
    std::size_t bytes=0;
    for(std::size_t i=first;i<rows.size();++i){
        if(rows[i].size()>block_bytes-bytes)throw std::length_error("worker block byte limit exceeded");
        bytes+=rows[i].size();
    }
    auto request=pack('G',{std::to_string(remaining)});
    request.reserve(request.size()+bytes+4*(rows.size()-first));
    for(std::size_t i=first;i<rows.size();++i){
        const auto length=size_bytes(rows[i].size());
        request.append(length.data(),length.size());
        request.append(rows[i]);
    }
    return request;
}

}
#endif
