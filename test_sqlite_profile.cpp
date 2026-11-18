#include "d0.hpp"

#include <iostream>
#include <stdexcept>
#include <string_view>
#ifdef D0_WINSQLITE
#include <winsqlite/winsqlite3.h>
#else
#include <sqlite3.h>
#endif

int main(int argc,char** argv)try{
    if(argc<2)return 2;
    const std::string_view profile=argv[1];
    const bool corrected=d0::SqliteWindow::wal_full_available();
    std::cout<<sqlite3_sourceid()<<'\n';
    if(profile=="normal"&&argc==2)return 0;
    if(profile!="corrected"||argc!=3)return 2;
    if(!corrected)throw std::runtime_error("Corrected profile requires corrected native SQLite");
    const std::string path=argv[2];
    d0::Engine engine;
    d0::ProgramRequest request{d0::Z(7ul), {}};
    d0::SqliteWindow window(path,d0::SqliteWindow::Mode::wal_full);
    engine.track_console_cache(true);
    auto root=engine.resolve(request.pid.v,nullptr,path,true,nullptr,&window);
    d0::Z horizon(5ul);
    auto result=engine.evaluate_analyzed(root.id,{d0::Z(3ul),d0::Z(4ul)},horizon.v,0);
    if(!result.terminated||mpz_cmp_ui(result.first_zero.v,1)||mpz_cmp_ui(result.values[1].v,7))
        throw std::runtime_error("Native SQLite profile computed a different STOP");
    if(!engine.checkpoint_console(path,request,&window)||engine.checkpoint_console(path,request,&window))
        throw std::runtime_error("Native WAL FULL checkpoint or no-op checkpoint failed");
    window.close();
    return 0;
}catch(const std::exception& error){
    std::cerr<<error.what()<<'\n';
    return 1;
}
