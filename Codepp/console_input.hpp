#ifndef PID_CONSOLE_INPUT_HPP
#define PID_CONSOLE_INPUT_HPP

#include "d0.hpp"
#include "numeric_limit.hpp"
#include <algorithm>
#include <optional>
#include <string_view>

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

inline bool read_quantity(std::string_view token,Z& value){
    if(!decimal(token))return false;
    const auto first=token.find_first_not_of('0');
    if(first==token.npos)return true;
    token.remove_prefix(first);
    // A d-digit decimal integer needs at least 3(d-1)+1 bits.
    if(token.size()-1>(numeric_limit::bits-1)/3)return false;
    value=Z(std::string(token));
    return mpz_sizeinbase(value.v,2)<=numeric_limit::bits;
}

struct Input {
    Vector values;
    std::vector<bool> marked;
    Z upper;
    std::size_t sweep;
    explicit Input(std::size_t width):values(width),marked(width),sweep(width){}
};

inline std::optional<Input> parse_input(std::string_view line,std::size_t width,std::size_t limit){
    if(line.size()>limit)return std::nullopt;
    const numeric_limit::Scope numeric(numeric_limit::console_bits);
    line=trim(line);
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
        if(!read_quantity(lower,input.values[i]))return std::nullopt;
        if(hyphen!=token.npos){
            const auto upper=token.substr(hyphen+1);
            if(input.sweep!=width||!read_quantity(upper,input.upper))return std::nullopt;
            if(mpz_cmp(input.values[i].v,input.upper.v)>0)return std::nullopt;
            input.sweep=i;
        }
    }
    if(mpz_sgn(input.upper.v)==0&&std::none_of(input.values.begin(),input.values.end(),
                                    [](const Z& z){return mpz_sgn(z.v)!=0;}))return std::nullopt;
    return input;
}

inline std::string format_state(const Vector& values,const std::vector<bool>& marked){
    std::size_t remaining=numeric_limit::console_bits;
    for(const auto& value:values){
        const auto bits=mpz_sizeinbase(value.v,2);
        if(bits>remaining)numeric_limit::exceeded();
        remaining-=bits;
    }
    std::string line;
    for(std::size_t i=0;i<values.size();++i){
        if(i)line+=' ';
        if(marked[i])line+='(';
        line+=values[i].str();
        if(marked[i])line+=')';
    }
    return line;
}

}

#endif
