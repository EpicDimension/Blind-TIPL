/* Mutable cooking rows become immutable only after cache admission.
   The wire format and portable admission charges remain unchanged. */
class FrozenRows {
    Dense pending;std::vector<SharedForm> retained;bool frozen=false;
public:
    FrozenRows()=default;
    FrozenRows(Dense rows):pending(std::move(rows)){}
    FrozenRows&operator=(Dense rows){pending=std::move(rows);retained.clear();frozen=false;return *this;}
    Dense&stage(){if(frozen)throw std::logic_error("attempt to mutate admitted rows");return pending;}
    std::size_t size()const{return frozen?retained.size():pending.size();}
    bool empty()const{return size()==0;}
    const Vector&operator[](std::size_t i)const{return frozen?retained[i].get():pending[i];}
    void push_back(Vector row){stage().push_back(std::move(row));}
    struct iterator {const FrozenRows*rows;std::size_t index;const Vector&operator*()const{return (*rows)[index];}iterator&operator++(){++index;return *this;}bool operator!=(const iterator&other)const{return index!=other.index;}};
    iterator begin()const{return {this,0};}iterator end()const{return {this,size()};}
    Dense materialize()const{Dense out;out.reserve(size());for(const auto&row:*this)out.push_back(row);return out;}
    Dense release(){if(frozen)return materialize();return std::move(pending);}
    void share(SharedFormPool&pool){if(frozen){for(auto&row:retained)pool.intern(row);return;}retained.reserve(pending.size());for(auto&row:pending)retained.push_back(pool.adopt(row));Dense().swap(pending);frozen=true;}
};
