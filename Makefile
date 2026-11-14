CC = cc
CXX = c++
CPPFLAGS ?=
CFLAGS ?= -std=c99 -Os -Wall -Wextra -Wpedantic
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Wpedantic
LDFLAGS ?=
LDLIBS ?= -lgmp
THREAD_FLAGS ?= -pthread
SQLITE ?= 1
DEPFLAGS = -MMD -MP
D0_OBJECTS = build/pid_codec.o build/l0_control.o build/l0_topology.o build/l0_generic.o
ifeq ($(SQLITE),1)
D0_TARGET = build/d0
CONSOLE_TARGET = build/console
D0_SQLITE_TESTS = test_d0_sqlite test_d0_guarded_sqlite test_l0_sqlite test_nonrenewable_sqlite test_finite_d0_sqlite test_hot_d0_sqlite test_finite_delta_sqlite test_extensions test_feedback_sqlite test_fir_after_load test_hot_plan test_l0_generic_sqlite test_small_power_sqlite test_small_power_wide_sqlite test_coefficient_squares test_weighted_power test_gather_unit test_zero_cache test_polynomial_sharing test_polynomial_sharing_native test_fibonacci_legacy test_guarded_restore_integrity test_support_sqlite_integrity test_universal_zero test_guarded_onepass test_l0_global test_l0_lower_reader test_legacy_ladders test_jordan3 test_matrix_apply_paths test_matrix_project_paths test_matrix_empty_maps test_matrix_identity_code test_d0_input_masks test_rank_profile test_power_base_cache test_l0_date_only test_l0_projective
D0_SQLITE_TESTS += test_l0_calendar_progress test_l0_linear test_l0_four test_l0_next test_repl test_console_checkpoint
else ifeq ($(SQLITE),0)
D0_TARGET = build/d0-nosqlite
CONSOLE_TARGET = build/console-nosqlite
D0_SQLITE_TESTS =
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
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

build/pid_codec.o: pid.c Makefile | build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

build/%.o: %.cpp Makefile | build
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

build/d0-sqlite.o: D0_DEFINES = -DD0_SQLITE
build/d0-sqlite.o build/d0-nosqlite.o: d0.cpp Makefile | build
	$(CXX) $(CPPFLAGS) $(D0_DEFINES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

build/console_main.o: d0_main.cpp Makefile | build
	$(CXX) $(CPPFLAGS) -DD0_INTERACTIVE_DEFAULT $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

build/d0: $(D0_OBJECTS) build/d0-sqlite.o build/d0_main.o
build/console: $(D0_OBJECTS) build/d0-sqlite.o build/console_main.o
build/d0 build/console:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -lsqlite3 -o $@

build/d0-nosqlite: $(D0_OBJECTS) build/d0-nosqlite.o build/d0_main.o
build/console-nosqlite: $(D0_OBJECTS) build/d0-nosqlite.o build/console_main.o
build/d0-nosqlite build/console-nosqlite:
	$(CXX) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

check: build/pid build/test_api
	./build/test_api
	python3 -B test_c.py

build/test_cubic_convolution: build/test_cubic_convolution_native.o
build/test_jordan3: build/test_jordan3_native.o
build/test_l0_core_bound: build/test_l0_core_bound.o
build/test_l0_generic: build/test_l0_generic_native.o build/l0_control.o build/l0_generic.o
build/test_cubic_convolution build/test_jordan3 build/test_l0_core_bound build/test_l0_generic:
	$(CXX) $^ $(LDFLAGS) $(LDLIBS) -o $@

build/test_matrix_intern: build/test_matrix_intern_native.o build/d0-nosqlite.o $(D0_OBJECTS)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $^ $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

check-d0: $(D0_TARGET) $(CONSOLE_TARGET) build/test_cubic_convolution build/test_jordan3 build/test_l0_core_bound build/test_l0_generic build/test_matrix_intern
	./build/test_cubic_convolution
	./build/test_jordan3
	./build/test_l0_core_bound
	./build/test_l0_generic
	./build/test_l0_generic --stable-core
	./build/test_l0_generic --bounded-ray
	./build/test_matrix_intern
	D0_CPP_EXE="$(abspath $(D0_TARGET))" D0_ENGINE_EXE="$(abspath $(D0_TARGET))" D0_CONSOLE_EXE="$(abspath $(CONSOLE_TARGET))" L0_GENERIC_EXE="$(abspath build/test_l0_generic)" python3 -B -m unittest test_d0 test_d0_cpp test_d0_facts test_d0_guarded test_l0_components test_hierarchy test_hierarchy_clocks test_nonrenewable test_finite_d0 test_hot_d0 test_finite_delta test_d0_synthesis test_census_d0 test_pair_phases test_pair_phases_cpp test_finite_returns test_finite_returns_cpp test_finite_returns_crosscheck test_positive_fir test_hot_coexistence test_plan_prefix_activity test_l0_generic test_l0_dynamic test_l0_orbits test_l0_classify test_l0_flat test_l0_total_regression test_l0_generic_wire test_l0_flat_cross test_l0_native_storage test_l0_topology test_small_power test_small_power2 test_fibonacci_power test_cubic_convolution test_l0_core_bound $(D0_SQLITE_TESTS)

-include $(wildcard build/*.d)

.PHONY: all console check check-d0
