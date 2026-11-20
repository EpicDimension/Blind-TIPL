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
BUILD_DIR ?= build
ifeq ($(strip $(BUILD_DIR)),)
$(error BUILD_DIR must name a directory)
endif
DEPFLAGS = -MMD -MP
LOCAL_INCLUDES = -iquote Codepp -iquote Codepp/Testing
vpath %.c Codepp Codepp/Testing
vpath %.cpp Codepp Codepp/Testing
D0_OBJECTS = $(addprefix $(BUILD_DIR)/,pid_codec.o l0_control.o l0_topology.o l0_generic.o)
STANDALONE_TESTS = census_l0 test_cubic_convolution_native test_jordan3_native \
	test_l0_core_bound test_small_power_native test_finite_returns_monomial \
	test_finite_returns_native test_finite_returns_sqlite test_positive_fir_native test_plan_prefix_activity
CONTROL_TESTS = test_l0_control_native benchmark_l0_clocks_native test_l0_lower_reader \
	test_l0_orbit_lifetimes test_l0_orbit_restore
NATIVE_TESTS = $(STANDALONE_TESTS) $(CONTROL_TESTS) test_api test_l0_generic \
	test_l0_topology_native test_matrix_intern_native test_sqlite_profile test_recovery_checkpoint \
	test_console_terminal_native

ifeq ($(SQLITE),1)
D0_TARGET = $(BUILD_DIR)/d0
CONSOLE_TARGET = $(BUILD_DIR)/console
else ifeq ($(SQLITE),0)
D0_TARGET = $(BUILD_DIR)/d0-nosqlite
CONSOLE_TARGET = $(BUILD_DIR)/console-nosqlite
else
$(error SQLITE must be 0 or 1)
endif

all: $(BUILD_DIR)/pid $(D0_TARGET) $(CONSOLE_TARGET)

console: $(CONSOLE_TARGET)

$(BUILD_DIR):
	mkdir -p "$@"

# Make does not track changes to effective command-line options. Only replace
# a signature when its contents change, so repeated invocations are no-ops.
shell_quote = '$(subst ','"'"',$1)'
# Read child environment values from the shell to preserve literal dollars.
environment_entry = if [ "$${$1+x}" ]; then printf '%s\n' "$1=$${$1}"; else printf '%s\n' "$1 (unset)"; fi;
define update_config
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); \
	trap 'rm -f "$$tmp"' EXIT; \
	{ printf '%s\n' $(foreach option,$1,$(call shell_quote,$(option)=$($(option)))); \
	  $(foreach option,$2,$(call environment_entry,$(option))) } > "$$tmp"; \
	if ! cmp -s "$$tmp" "$@"; then mv -f "$$tmp" "$@"; fi
endef

.PHONY: force-config
force-config:

$(BUILD_DIR)/.c-config: force-config | $(BUILD_DIR)
	$(call update_config,CC CPPFLAGS LOCAL_INCLUDES CFLAGS DEPFLAGS,PATH CPATH C_INCLUDE_PATH COMPILER_PATH)

$(BUILD_DIR)/.cxx-config: force-config | $(BUILD_DIR)
	$(call update_config,CXX CPPFLAGS LOCAL_INCLUDES CXXFLAGS THREAD_FLAGS DEPFLAGS,PATH CPATH CPLUS_INCLUDE_PATH COMPILER_PATH)

$(BUILD_DIR)/.sqlite-config: force-config | $(BUILD_DIR)
	$(call update_config,SQLITE_CFLAGS)

$(BUILD_DIR)/.link-config: force-config | $(BUILD_DIR)
	$(call update_config,LDFLAGS LDLIBS THREAD_FLAGS,LIBRARY_PATH COMPILER_PATH LD_RUN_PATH)

$(BUILD_DIR)/.sqlite-link-config: force-config | $(BUILD_DIR)
	$(call update_config,SQLITE_LIBS SQLITE_PROFILE)

$(addprefix $(BUILD_DIR)/,pid d0 console benchmark_public d0-nosqlite console-nosqlite $(NATIVE_TESTS) test_cubic_convolution test_jordan3 test_matrix_intern): $(BUILD_DIR)/.link-config
$(addprefix $(BUILD_DIR)/,d0 console benchmark_public test_matrix_intern_native test_sqlite_profile test_recovery_checkpoint): $(BUILD_DIR)/.sqlite-link-config

# The signature prerequisites are not linker inputs.
link_objects = $(filter %.o,$^)

$(BUILD_DIR)/pid: $(BUILD_DIR)/pid_codec.o $(BUILD_DIR)/main.o
$(BUILD_DIR)/test_api: $(BUILD_DIR)/pid_codec.o $(BUILD_DIR)/test_api.o
$(BUILD_DIR)/pid $(BUILD_DIR)/test_api:
	$(CC) $(link_objects) $(LDFLAGS) $(LDLIBS) -o $@

$(BUILD_DIR)/%.o: %.c Makefile $(BUILD_DIR)/.c-config | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/pid_codec.o: Codepp/pid.c Makefile $(BUILD_DIR)/.c-config | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/%.o: %.cpp Makefile $(BUILD_DIR)/.cxx-config | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/test_sqlite_profile.o: Codepp/Testing/test_sqlite_profile.cpp Makefile $(BUILD_DIR)/.cxx-config $(BUILD_DIR)/.sqlite-config | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) $(SQLITE_CFLAGS) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/d0-sqlite.o: Codepp/d0.cpp Makefile $(BUILD_DIR)/.cxx-config $(BUILD_DIR)/.sqlite-config | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) -DD0_SQLITE $(SQLITE_CFLAGS) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/d0-nosqlite.o: Codepp/d0.cpp Makefile $(BUILD_DIR)/.cxx-config | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/console_main.o: Codepp/d0_main.cpp Makefile $(BUILD_DIR)/.cxx-config | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) -DD0_INTERACTIVE_DEFAULT $(LOCAL_INCLUDES) $(CXXFLAGS) $(THREAD_FLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/d0: $(D0_OBJECTS) $(BUILD_DIR)/d0-sqlite.o $(BUILD_DIR)/d0_main.o
$(BUILD_DIR)/console: $(D0_OBJECTS) $(BUILD_DIR)/d0-sqlite.o $(BUILD_DIR)/console_main.o
$(BUILD_DIR)/benchmark_public: $(D0_OBJECTS) $(BUILD_DIR)/d0-sqlite.o $(BUILD_DIR)/benchmark_public.o
$(BUILD_DIR)/d0 $(BUILD_DIR)/console $(BUILD_DIR)/benchmark_public:
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) $(SQLITE_LIBS) -o $@

$(BUILD_DIR)/d0-nosqlite: $(D0_OBJECTS) $(BUILD_DIR)/d0-nosqlite.o $(BUILD_DIR)/d0_main.o
$(BUILD_DIR)/console-nosqlite: $(D0_OBJECTS) $(BUILD_DIR)/d0-nosqlite.o $(BUILD_DIR)/console_main.o
$(BUILD_DIR)/d0-nosqlite $(BUILD_DIR)/console-nosqlite:
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

$(addprefix $(BUILD_DIR)/,$(STANDALONE_TESTS)): $(BUILD_DIR)/%: $(BUILD_DIR)/%.o
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

$(BUILD_DIR)/test_console_terminal_native: $(BUILD_DIR)/test_console_terminal_native.o
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) -o $@

$(addprefix $(BUILD_DIR)/,$(CONTROL_TESTS)): $(BUILD_DIR)/%: $(BUILD_DIR)/%.o $(BUILD_DIR)/l0_control.o
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

$(BUILD_DIR)/test_l0_generic: $(BUILD_DIR)/test_l0_generic_native.o $(BUILD_DIR)/l0_control.o $(BUILD_DIR)/l0_generic.o
$(BUILD_DIR)/test_l0_topology_native: $(BUILD_DIR)/test_l0_topology_native.o $(BUILD_DIR)/l0_topology.o
$(BUILD_DIR)/test_l0_generic $(BUILD_DIR)/test_l0_topology_native:
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

$(BUILD_DIR)/test_matrix_intern_native $(BUILD_DIR)/test_sqlite_profile $(BUILD_DIR)/test_recovery_checkpoint: $(BUILD_DIR)/%: $(BUILD_DIR)/%.o $(BUILD_DIR)/d0-sqlite.o $(D0_OBJECTS)
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) $(SQLITE_LIBS) -o $@

# The original direct driver targets remain available.
$(BUILD_DIR)/test_cubic_convolution: $(BUILD_DIR)/test_cubic_convolution_native.o
$(BUILD_DIR)/test_jordan3: $(BUILD_DIR)/test_jordan3_native.o
$(BUILD_DIR)/test_cubic_convolution $(BUILD_DIR)/test_jordan3:
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@
$(BUILD_DIR)/test_matrix_intern: $(BUILD_DIR)/test_matrix_intern_native.o $(BUILD_DIR)/d0-nosqlite.o $(D0_OBJECTS)
	$(CXX) $(link_objects) $(LDFLAGS) $(THREAD_FLAGS) $(LDLIBS) -o $@

check: $(BUILD_DIR)/pid $(BUILD_DIR)/test_api
	"$(abspath $(BUILD_DIR)/test_api)"
	PID_C_EXE="$(abspath $(BUILD_DIR)/pid)" $(PYTHON) -B UTests/test_c.py

ifeq ($(SQLITE),1)
check-d0-build: all $(addprefix $(BUILD_DIR)/,$(NATIVE_TESTS))

check-d0: check-d0-build
	$(PYTHON) -B check_suite.py --sqlite-profile "$(SQLITE_PROFILE)" --native-dir "$(BUILD_DIR)"
else
check-d0 check-d0-build:
	@echo 'check-d0 requires SQLite. Use make all SQLITE=0 to build without persistence.' >&2
	@exit 2
endif

-include $(wildcard $(BUILD_DIR)/*.d)

.PHONY: all console check check-d0 check-d0-build
