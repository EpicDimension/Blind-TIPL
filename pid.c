#include "pid.h"
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned long U;
typedef struct { U control[2]; unsigned count; } Frame;
static const pid_limits unlimited = {{0, 0, 0, 0}, 0};

static int bounded(const pid_limits *l, unsigned field)
{ return (l->mask & (1u << field)) != 0; }

static int valid(const pid_limits *l)
{ return !(l->mask & ~15u) && (!bounded(l, PID_VARIABLES) || l->value[PID_VARIABLES]); }

static int reserve(void *p, size_t *capacity, size_t need, size_t size, void **out)
{
    void *next;
    size_t count = *capacity;
    if (need <= count) { *out = p; return PID_OK; }
    if (need > SIZE_MAX / size) return PID_OVERFLOW;
    count = count <= (SIZE_MAX / size) / 2 ? count * 2 : need;
    if (count < need) count = need;
    next = realloc(p, count * size);
    if (!next) return PID_MEMORY;
    *out = next; *capacity = count;
    return PID_OK;
}

static size_t lower(const U *v, size_t n, U x)
{
    size_t lo = 0, hi = n;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (v[mid] < x) lo = mid + 1; else hi = mid;
    }
    return lo;
}

static void insert(U *v, size_t *n, U x)
{
    size_t at = lower(v, *n, x);
    memmove(v + at + 1, v + at, (*n - at) * sizeof(*v));
    v[at] = x; ++*n;
}

static U select_variable(U rank, const U *blocked, size_t nb, const U *previous, size_t np)
{
    size_t i, lo = 0, hi = nb;
    for (i = 0; i < np; ++i) {
        if (previous[i] - (U)lower(blocked, nb, previous[i]) > rank) break;
        ++rank;
    }
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (blocked[mid] - (U)mid <= rank) lo = mid + 1; else hi = mid;
    }
    return rank + (U)lo;
}

static void shape(unsigned sid, unsigned s[3])
{
    s[0] = sid < 18 ? sid % 2 + 1 : 1;
    s[1] = sid < 18 ? sid / 2 % 3 : (sid - 18) % 2;
    s[2] = sid < 18 ? sid / 6 : (sid - 18) / 2;
}

static unsigned alphabet(const pid_limits *l, U blocked, U depth, U deltas,
                         U children, unsigned char a[22])
{
    unsigned sid, s[3], n = 0;
    int calls = (!bounded(l, PID_DEPTH) || depth < l->value[PID_DEPTH])
             && (!bounded(l, PID_CHILDREN) || children < l->value[PID_CHILDREN]);
    U capacity = ULONG_MAX;
    if (bounded(l, PID_VARIABLES)) {
        if (blocked >= l->value[PID_VARIABLES]) return 0;
        capacity = l->value[PID_VARIABLES] - blocked;
    }
    for (sid = 0; sid < 22; ++sid) {
        shape(sid, s);
        if (sid < 18) {
            if (s[0] + s[1] + s[2] > capacity) continue;
            if (s[0] == 2 && bounded(l, PID_DELTAS) && deltas >= l->value[PID_DELTAS]) continue;
        } else if (!calls || 2 + s[2] > capacity) continue;
        a[n++] = (unsigned char)sid;
    }
    return n;
}

/* Exact radix for one operand. The all-new option, if present, is zero. */
static int operand(U available, U start, unsigned remaining, U total,
                   const pid_limits *l, U *radix, int *fresh)
{
    U last = available - start, missing = 0;
    *fresh = 1;
    if (bounded(l, PID_VARIABLES)) {
        U budget;
        if (total > l->value[PID_VARIABLES]) return PID_LIMIT;
        budget = l->value[PID_VARIABLES] - total;
        *fresh = budget >= remaining;
        if (budget < remaining - 1u) missing = remaining - 1u - budget;
    }
    if (missing > last) return PID_LIMIT;
    last -= missing;
    if (*fresh && last == ULONG_MAX) return PID_OVERFLOW;
    *radix = last + (unsigned)*fresh;
    return *radix ? PID_OK : PID_LIMIT;
}

static int read_roles(mpz_t cursor, pid_row *row, U *total, const U *blocked,
                      size_t nb, const pid_limits *l)
{
    U available = *total - (U)nb, previous[6];
    size_t np = 0;
    unsigned role;
    for (role = 0; role < 3; ++role) {
        U start = 0, old[2];
        unsigned nold = 0, pos = 0;
        while (pos < row->size[role]) {
            U radix, choice;
            int fresh, status = operand(available, start, row->size[role] - pos,
                                        *total, l, &radix, &fresh);
            if (status) return status;
            choice = mpz_fdiv_q_ui(cursor, cursor, radix);
            if (fresh && !choice) {
                unsigned remaining = row->size[role] - pos;
                if (*total > ULONG_MAX - remaining) return PID_OVERFLOW;
                while (pos < row->size[role]) row->variable[role][pos++] = (*total)++;
            } else {
                start += choice + (unsigned)!fresh;
                old[nold] = select_variable(start - 1, blocked, nb, previous, np);
                row->variable[role][pos++] = old[nold++];
            }
        }
        available -= nold;
        for (pos = 0; pos < nold; ++pos) insert(previous, &np, old[pos]);
    }
    return PID_OK;
}

static void digit(mpz_t result, mpz_t weight, U value, U radix)
{
    mpz_addmul_ui(result, weight, value);
    mpz_mul_ui(weight, weight, radix);
}

static int write_roles(mpz_t result, mpz_t weight, const pid_row *row, U total,
                       const U *blocked, size_t nb, const pid_limits *l)
{
    U available = total - (U)nb, previous[6];
    size_t np = 0;
    unsigned role;
    for (role = 0; role < 3; ++role) {
        U start = 0, old[2];
        unsigned pos = 0, nold = 0;
        while (pos < row->size[role]) {
            U radix, value, variable = row->variable[role][pos];
            unsigned remaining = row->size[role] - pos;
            int fresh, status = operand(available, start, remaining, total, l, &radix, &fresh);
            if (status) return status;
            if (variable >= total) {
                if (!fresh) return PID_LIMIT;
                digit(result, weight, 0, radix);
                if (total > ULONG_MAX - remaining) return PID_OVERFLOW;
                total += remaining;
                pos += remaining;
            } else {
                U position = variable - (U)lower(blocked, nb, variable)
                                      - (U)lower(previous, np, variable);
                if (position < start) return PID_LIMIT;
                value = position - start + (unsigned)fresh;
                if (value >= radix) return PID_LIMIT;
                digit(result, weight, value, radix);
                start = position + 1;
                old[nold++] = variable;
                ++pos;
            }
        }
        available -= nold;
        for (pos = 0; pos < nold; ++pos) insert(previous, &np, old[pos]);
    }
    return PID_OK;
}

static int walk(mpz_ptr result, const mpz_t pid, const pid_limits *source,
                const pid_limits *target, pid_emit emit, void *context)
{
    mpz_t cursor, weight;
    U *blocked = NULL, total = 0, depth = 0, deltas = 0, children = 0;
    size_t nb = 0, block_capacity = 0, stack_capacity = 0;
    Frame *stack = NULL;
    int first = 0, status = PID_OK;
    if (!source) source = &unlimited;
    if (!target) target = &unlimited;
    if (mpz_sgn(pid) <= 0 || !valid(source) || !valid(target)) return PID_INVALID;
    mpz_init_set(cursor, pid); mpz_init_set_ui(weight, 1);
    while (mpz_sgn(cursor) || first) {
        unsigned char src[22], dst[22];
        unsigned count = alphabet(source, (U)nb, depth, deltas, children, src);
        unsigned target_count = 0, choice, sid, i;
        U old_total = total;
        pid_row row;
        if (!count) { status = PID_LIMIT; break; }
        if (result) target_count = alphabet(target, (U)nb, depth, deltas, children, dst);
        if (!first) mpz_sub_ui(cursor, cursor, 1);
        choice = (unsigned)mpz_fdiv_q_ui(cursor, cursor, count + (unsigned)(depth && !first));
        if (choice == count) {
            Frame frame = stack[--depth];
            if (result) {
                if (!target_count) { status = PID_LIMIT; break; }
                digit(result, weight, 0, target_count + 1u);
            }
            for (i = 0; i < frame.count; ++i) {
                size_t at = lower(blocked, nb, frame.control[i]);
                memmove(blocked + at, blocked + at + 1, (nb - at - 1) * sizeof(*blocked));
                --nb;
            }
            mpz_add_ui(cursor, cursor, 1);
            first = 0;
            if (emit && emit(-1, NULL, context)) { status = PID_CALLBACK; break; }
            continue;
        }
        sid = src[choice];
        shape(sid, row.size);
        status = read_roles(cursor, &row, &total, blocked, nb, source);
        if (status) break;
        if (result) {
            for (i = 0; i < target_count && dst[i] != sid; ++i) {}
            if (i == target_count) { status = PID_LIMIT; break; }
            digit(result, weight, i + (unsigned)!first,
                  target_count + (unsigned)(depth && !first));
            status = write_roles(result, weight, &row, old_total, blocked, nb, target);
            if (status) break;
        }
        if (sid >= 18) {
            Frame *frame;
            void *next;
            if (depth == ULONG_MAX || children == ULONG_MAX || (uintmax_t)depth >= (uintmax_t)SIZE_MAX
                    || nb > SIZE_MAX - 2) { status = PID_OVERFLOW; break; }
            status = reserve(stack, &stack_capacity, (size_t)depth + 1, sizeof(*stack), &next);
            if (!status) {
                stack = next;
                status = reserve(blocked, &block_capacity, nb + 2, sizeof(*blocked), &next);
                if (!status) blocked = next;
            }
            if (status) break;
            frame = &stack[depth++];
            frame->control[0] = row.variable[0][0]; frame->count = 1;
            if (row.size[2]) frame->control[frame->count++] = row.variable[2][0];
            for (i = 0; i < frame->count; ++i) insert(blocked, &nb, frame->control[i]);
            ++children; first = 1;
        } else {
            if ((sid & 1u) && deltas == ULONG_MAX) { status = PID_OVERFLOW; break; }
            deltas += sid & 1u; first = 0;
        }
        if (emit && emit(sid >= 18, &row, context)) { status = PID_CALLBACK; break; }
    }
    /* EOF closes the final branch, without writing any target digits. */
    while (!status && depth && emit) {
        --depth;
        if (emit(-1, NULL, context)) status = PID_CALLBACK;
    }
    free(stack); free(blocked); mpz_clear(cursor); mpz_clear(weight);
    return status;
}

int pid_decode(const mpz_t pid, const pid_limits *limits, pid_emit emit, void *context)
{ return walk(NULL, pid, limits, NULL, emit, context); }

int pid_translate(mpz_t result, const mpz_t pid, const pid_limits *source, const pid_limits *target)
{
    mpz_t temporary;
    int status;
    mpz_init(temporary);
    status = walk(temporary, pid, source, target, NULL, NULL);
    if (!status) mpz_swap(result, temporary);
    mpz_clear(temporary);
    return status;
}

const char *pid_error(int status)
{
    static const char *const errors[] = {"ok", "invalid PID or limits", "target cannot represent program",
        "native index or size overflow", "out of memory", "callback stopped decoding"};
    return status >= 0 && status <= PID_CALLBACK ? errors[status] : "unknown error";
}
