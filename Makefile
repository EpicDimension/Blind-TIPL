PYTHON ?= python3
CPPFLAGS ?=
CFLAGS ?= -std=c99 -Os -Wall -Wextra -Wpedantic
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Wpedantic
LDFLAGS ?=
LDLIBS ?= -lgmp
THREAD_FLAGS ?= -pthread
SQLITE ?= 1
SQLITE_CFLAGS ?=
SQLITE_LIBS ?= -lsqlite3
SQLITE_PROFILE ?= normal
DEPFLAGS = -MMD -MP
LOCAL_INCLUDES = -iquote Codepp -iquote Codepp/Testing
vpath %.c Codepp Codepp/Testing
vpath %.cpp Codepp Codepp/Testing
D0_OBJECTS = build/pid_codec.o build/l0_control.o build/l0_topology.o build/l0_generic.o
STANDALONE_TESTS = census_l0 test_cubic_convolution_native test_jordan3_native \
	test_l0_core_bound test_small_power_native test_finite_returns_monomial \
	test_finite_returns_native test_finite_returns_sqlite test_positive_fir_native test_plan_prefix_activity
CONTROL_TESTS = test_l0_control_native benchmark_l0_clocks_native test_l0_lower_reader \
	test_l0_orbit_lifetimes test_l0_orbit_restore
NATIVE_TESTS = $(STANDALONE_TESTS) $(CONTROL_TESTS) test_api test_l0_generic \
	test_l0_topology_native test_matrix_intern_native test_sqlite_profile test_recovery_checkpoint \
	test_console_terminal_native

ifeq ($(SQLITE),1)
D0_TARGET = build/d0
CONSOLE_TARGET = build/console
else ifeq ($(SQLITE),0)
D0_TARGET = build/d0-nosqlite
CONSOLE_TARGET = build/console-nosqlite
else
$(error SQLITE must be 0 or 1)
endif

all: build/pid $(D0_TARGET) $(CONSOLE_TARGET)

console: $(CONSOLE_TARGET)

build:
	mkdir -p $@

build/pid: build/pid_codec.o build/main.o
build/test_api: build/pid_codec.o build/test_api.o
build/pid build/test_api:
	$(CC) $^ $(LDFLAGS) $(LDLIBS) -o $@

build/%.o: %.c Makefile | build
	$(CC) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

build/pid_codec.o: Codepp/pid.c Makefile | build
	$(CC) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

build/%.o: %.cpp Makefile | build
	$(CXX) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

build/d0-sqlite.o: D0_DEFINES = -DD0_SQLITE $(SQLITE_CFLAGS)
build/test_sqlite_profile.o: private CPPFLAGS += $(SQLITE_CFLAGS)
build/d0-sqlite.o build/d0-nosqlite.o: Codepp/d0.cpp Makefile | build
	$(CXX) $(CPPFLAGS) $(D0_DEFINES) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

build/console_main.o: Codepp/d0_main.cpp Makefile | build
	$(CXX) $(CPPFLAGS) -DD0_INTERACTIVE_DEFAULT $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

build/d0: $(D0_OBJECTS) build/d0-sqlite.o build/d0_main.o
build/console: $(D0_OBJECTS) build/d0-sqlite.o build/console_main.o
build/benchmark_public: $(D0_OBJECTS) build/d0-sqlite.o build/benchmark_public.o
build/d0 build/console build/benchmark_public:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) $(SQLITE_LIBS) -o $@

build/d0-nosqlite: $(D0_OBJECTS) build/d0-nosqlite.o build/d0_main.o
build/console-nosqlite: $(D0_OBJECTS) build/d0-nosqlite.o build/console_main.o
build/d0-nosqlite build/console-nosqlite:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

$(addprefix build/,$(STANDALONE_TESTS)): build/%: build/%.o
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

build/test_console_terminal_native: build/test_console_terminal_native.o
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) -o $@

$(addprefix build/,$(CONTROL_TESTS)): build/%: build/%.o build/l0_control.o
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

build/test_l0_generic: build/test_l0_generic_native.o build/l0_control.o build/l0_generic.o
build/test_l0_topology_native: build/test_l0_topology_native.o build/l0_topology.o
build/test_l0_generic build/test_l0_topology_native:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

build/test_matrix_intern_native build/test_sqlite_profile build/test_recovery_checkpoint: build/%: build/%.o build/d0-sqlite.o $(D0_OBJECTS)
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) $(SQLITE_LIBS) -o $@

# The original direct driver targets remain available.
build/test_cubic_convolution: build/test_cubic_convolution_native.o
build/test_jordan3: build/test_jordan3_native.o
build/test_cubic_convolution build/test_jordan3:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@
build/test_matrix_intern: build/test_matrix_intern_native.o build/d0-nosqlite.o $(D0_OBJECTS)
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

check: build/pid build/test_api
	./build/test_api
	PID_C_EXE="$(abspath build/pid)" $(PYTHON) -B UTests/test_c.py

ifeq ($(SQLITE),1)
check-d0-build: all $(addprefix build/,$(NATIVE_TESTS))

check-d0: check-d0-build
	$(PYTHON) -B check_suite.py --sqlite-profile "$(SQLITE_PROFILE)" --native-dir build
else
check-d0 check-d0-build:
	@echo 'check-d0 requires SQLite. Use make all SQLITE=0 to build without persistence.' >&2
	@exit 2
endif

-include $(wildcard build/*.d)

.PHONY: all console check check-d0 check-d0-build
