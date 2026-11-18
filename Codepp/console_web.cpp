#include "console_input.hpp"
#include "console_mode.hpp"
#include "console_opfs.h"
#include "instruction_limit.hpp"
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <new>
#include <sqlite3.h>

namespace {
using namespace d0;
using Clock = std::chrono::steady_clock;

constexpr std::size_t line_limit = 4u << 20;
constexpr char ok[] = "{\"ok\":true}";
constexpr char invalid[] = "{\"invalid\":true}";
constexpr char hex[] = "0123456789abcdef";

#if defined(PID_CONSOLE_D0)
constexpr auto mode = console::Mode::d0;
#elif defined(PID_CONSOLE_L0)
constexpr auto mode = console::Mode::l0;
#else
constexpr auto mode = console::Mode::canonical;
#endif
constexpr auto limits = console::mode_limits(mode);

std::string reply;

std::string json_string(std::string_view text){
    std::string out = "\"";
    for(unsigned char c : text){
        if(c == '"' || c == '\\') out += '\\';
        if(c < 32){
            out += "\\u00";
            out += hex[c >> 4];
            out += hex[c & 15];
        }else{
            out += static_cast<char>(c);
        }
    }
    out += '"';
    return out;
}

double elapsed_ms(Clock::time_point since){
    return std::chrono::duration<double, std::milli>(Clock::now() - since).count();
}

std::string metrics(std::uint64_t bytes, double ms){
    return ",\"bytes\":" + std::to_string(bytes) + ",\"ms\":" + std::to_string(ms);
}

const char* result(std::string body){
    reply = "{\"ok\":true" + std::move(body) + "}";
    return reply.c_str();
}

template<class Action>
const char* report(Action action){
    try{
        return action();
    }catch(const std::bad_alloc&){
        // The Worker owns the Wasm heap. A fresh one can reopen the last committed image.
        std::abort();
    }catch(const std::exception& error){
        reply = "{\"error\":" + json_string(error.what()) + "}";
        return reply.c_str();
    }
}

const char* resolve_name(ResolveSource source){
    switch(source){
    case ResolveSource::ram: return "ram";
    case ResolveSource::sqlite: return "sqlite";
    case ResolveSource::cooked: return "cooked";
    }
    return "cooked";
}

class Session {
    Engine engine;
    std::string path;
    ProgramRequest program{Z(), limits};
    Analysis analysis;
    std::optional<console::Input> input;
    std::size_t retained = 0;
    std::uint64_t saved_bytes = 0;
    double saved_ms = 0;
    bool active = false;

    std::size_t growth(){
        const auto before = retained;
        retained = engine.console_retained_bytes();
        return retained > before ? retained - before : 0;
    }

    void save(bool force = false){
        if(path.empty() || (!force && !engine.console_checkpoint_pending())) return;
        const auto start = Clock::now();
        pid_opfs_take_quota_exceeded();
        try{
            saved_bytes += engine.checkpoint_console(path, program);
            saved_ms += elapsed_ms(start);
        }catch(const std::runtime_error& error){
            // SQLite can do more OPFS I/O while rolling back. Use the quota
            // signal from the whole checkpoint and check the returned error.
            if(!pid_opfs_take_quota_exceeded() ||
               std::string_view(error.what()) != sqlite3_errstr(SQLITE_FULL)) throw;
            path.clear();
        }
    }

    const char* cache_mode() const{
        return path.empty() ? ",\"persistent\":false" : "";
    }

public:
    explicit Session(bool persistent) : path(persistent ? PID_OPFS_PATH : ""){
        engine.track_console_cache(persistent);
        retained = engine.console_retained_bytes();
    }

    const char* select(std::string_view text){
        if(active) throw std::logic_error("Ya hay un PID seleccionado.");
        text = console::trim(text);
        if(text.size() > line_limit || !console::decimal(text)) return invalid;
        const auto first = text.find_first_not_of('0');
        if(first == text.npos) return invalid;
        const instruction_limit::Scope instructions;
        const numeric_limit::Scope numeric(numeric_limit::console_bits);
        const auto start = Clock::now();
        Z pid(std::string(text.substr(first)));
        ResolveSource source = ResolveSource::cooked;
        Analysis selected;
        pid_opfs_take_quota_exceeded();
        try{
            selected = engine.resolve(pid.v, &program.limits, path, true, &source);
        }catch(const std::runtime_error& error){
            // A hot journal can require OPFS writes while opening the cache.
            if(!pid_opfs_take_quota_exceeded() ||
               std::string_view(error.what()) != sqlite3_errstr(SQLITE_FULL)) throw;
            path.clear();
            selected = engine.resolve(pid.v, &program.limits, path, true, &source);
        }
        const auto duration = elapsed_ms(start);
        const auto bytes = source == ResolveSource::ram ? 0 : growth();
        program.pid = std::move(pid);
        analysis = std::move(selected);
        saved_bytes = 0;
        saved_ms = 0;
        save(true);
        active = true;
        return result(",\"width\":" + std::to_string(analysis.width) +
                      ",\"pid\":" + json_string(program.pid.str()) +
                      ",\"source\":" + json_string(resolve_name(source)) + metrics(bytes, duration) +
                      cache_mode());
    }

    const char* evaluate(std::string_view text){
        if(!active) throw std::logic_error("Selecciona un PID primero.");
        input = console::parse_input(text, analysis.width, line_limit);
        if(!input) return invalid;
        if(input->sweep != input->values.size() &&
           std::none_of(input->values.begin(), input->values.end(), [](const Z& value){
               return mpz_sgn(value.v) != 0;
           })){
            mpz_set_ui(input->values[input->sweep].v, 1);
        }
        return next();
    }

    const char* next(){
        if(!input) throw std::logic_error("No hay una evaluación en curso.");
        auto entry = std::move(*input);
        input.reset();
        const instruction_limit::Scope instructions;
        const numeric_limit::Scope numeric(numeric_limit::console_bits);
        const Z one(1ul);
        const auto start = Clock::now();
        const auto values = engine.apply_analyzed(analysis.id, entry.values, one.v);
        const auto duration = elapsed_ms(start);
        const auto row = console::format_state(values, entry.marked);
        save();
        const auto bytes = growth();
        const bool more = entry.sweep != entry.values.size() &&
                          mpz_cmp(entry.values[entry.sweep].v, entry.upper.v) < 0;
        if(more){
            mpz_add_ui(entry.values[entry.sweep].v, entry.values[entry.sweep].v, 1);
            input.emplace(std::move(entry));
        }
        return result(",\"row\":" + json_string(row) + ",\"more\":" +
                      (more ? "true" : "false") + metrics(bytes, duration) + cache_mode());
    }

    const char* leave(){
        if(!active) return result(metrics(0, 0));
        save();
        input.reset();
        active = false;
        return result(metrics(saved_bytes, saved_ms) + cache_mode());
    }
};

std::unique_ptr<Session> session;

Session& current(){
    if(!session) throw std::logic_error("La consola aún no está abierta.");
    return *session;
}
}

extern "C" const char* pid_cache_open(int persistent){
    return report([&]{
        if(session) throw std::logic_error("La consola ya está abierta.");
        if(persistent && pid_opfs_register() != SQLITE_OK)
            throw std::runtime_error("No se pudo registrar SQLite para OPFS.");
        session = std::make_unique<Session>(persistent != 0);
        return result(persistent ? ",\"persistent\":true" : ",\"persistent\":false");
    });
}

extern "C" const char* pid_cache_close(){
    return report([]{
        if(session){
            session->leave();
            session.reset();
        }
        return ok;
    });
}

extern "C" const char* pid_cache_select(const char* text){
    return report([&]{return current().select(text);});
}

extern "C" const char* pid_cache_evaluate(const char* text){
    return report([&]{return current().evaluate(text);});
}

extern "C" const char* pid_cache_next(){
    return report([]{return current().next();});
}

extern "C" const char* pid_cache_leave(){
    return report([]{return current().leave();});
}
