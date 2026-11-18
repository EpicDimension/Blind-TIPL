#ifndef PID_CONSOLE_MODE_HPP
#define PID_CONSOLE_MODE_HPP

#include "pid.h"
#include <optional>
#include <string_view>

namespace d0::console {

enum class Mode {canonical,d0,l0};

inline constexpr pid_limits mode_limits(Mode mode){
    return {{0,0,0,0},mode==Mode::d0?1u<<PID_DELTAS:mode==Mode::l0?1u<<PID_DEPTH:0u};
}

inline constexpr std::string_view mode_option(Mode mode){
    switch(mode){
        case Mode::d0:return "-D0";
        case Mode::l0:return "-L0";
        case Mode::canonical:return {};
    }
    return {};
}

inline constexpr std::optional<Mode> parse_mode(std::string_view value){
    if(value==mode_option(Mode::d0))return Mode::d0;
    if(value==mode_option(Mode::l0))return Mode::l0;
    return std::nullopt;
}

}

#endif
