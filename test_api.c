#include <stdio.h>
#include "pid.h"

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "line %d: %s\n", __LINE__, #x); return 1; \
} } while (0)

typedef struct {
    unsigned count, cancel;
    int verify, bad;
} trace;

static int event(int kind, const pid_row *row, void *context)
{
    trace *t = context;
    unsigned i = t->count++;
    if ((kind == -1) != (row == NULL)) t->bad = 1;
    if (t->verify) {
        int expected = i < 2 ? 1 : i == 2 ? 0 : -1;
        if (i >= 5 || kind != expected) t->bad = 1;
        if (i < 3 && (!row || row->size[0] != 1 || row->size[1]
                    || row->size[2] || row->variable[0][0] != i)) t->bad = 1;
    }
    return t->cancel && t->count == t->cancel;
}

int main(void)
{
    const pid_limits l0 = {{0, 0, 0, 0}, 1u << PID_DEPTH};
    const pid_limits bad_mask = {{0, 0, 0, 0}, 16u};
    const pid_limits bad_variables = {{0, 0, 0, 0}, 1u << PID_VARIABLES};
    mpz_t n, result;
    trace t;
    unsigned cancel;
    mpz_init_set_ui(n, 343);
    mpz_init_set_ui(result, 123456789);

    CHECK(pid_translate(result, n, &l0, NULL) == PID_OK);
    CHECK(mpz_cmp_ui(result, 507) == 0);
    CHECK(mpz_cmp_ui(n, 343) == 0);
    CHECK(pid_translate(n, n, &l0, NULL) == PID_OK);
    CHECK(mpz_cmp_ui(n, 507) == 0);
    CHECK(pid_translate(n, n, NULL, &l0) == PID_OK);
    CHECK(mpz_cmp_ui(n, 343) == 0);

    mpz_set_ui(result, 123456789);
    mpz_set_ui(n, 19);
    CHECK(pid_translate(result, n, NULL, &l0) == PID_LIMIT);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    CHECK(pid_translate(n, n, NULL, &l0) == PID_LIMIT);
    CHECK(mpz_cmp_ui(n, 19) == 0);
    CHECK(pid_translate(result, n, &bad_mask, NULL) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    CHECK(pid_translate(result, n, NULL, &bad_mask) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    CHECK(pid_translate(result, n, &bad_variables, NULL) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    CHECK(pid_translate(result, n, NULL, &bad_variables) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    mpz_set_ui(n, 0);
    CHECK(pid_translate(result, n, NULL, NULL) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);
    mpz_set_si(n, -1);
    CHECK(pid_translate(result, n, NULL, NULL) == PID_INVALID);
    CHECK(mpz_cmp_ui(result, 123456789) == 0);

    mpz_set_ui(n, 415);
    t = (trace){0, 0, 1, 0};
    CHECK(pid_decode(n, NULL, event, &t) == PID_OK);
    CHECK(t.count == 5 && !t.bad);
    CHECK(pid_decode(n, NULL, NULL, NULL) == PID_OK);
    for (cancel = 3; cancel <= 4; ++cancel) {
        t = (trace){0, cancel, 1, 0};
        CHECK(pid_decode(n, NULL, event, &t) == PID_CALLBACK);
        CHECK(t.count == cancel && !t.bad);
        t = (trace){0, 0, 1, 0};
        CHECK(pid_decode(n, NULL, event, &t) == PID_OK);
        CHECK(t.count == 5 && !t.bad);
    }
    mpz_set_ui(n, 5633207);
    t = (trace){0, 4, 0, 0};
    CHECK(pid_decode(n, NULL, event, &t) == PID_CALLBACK);
    CHECK(t.count == 4 && !t.bad);
    mpz_set_ui(n, 415);
    t = (trace){0, 0, 1, 0};
    CHECK(pid_decode(n, NULL, event, &t) == PID_OK);
    CHECK(t.count == 5 && !t.bad);
    CHECK(pid_translate(result, n, NULL, NULL) == PID_OK);
    CHECK(mpz_cmp_ui(result, 415) == 0);

    mpz_clear(n);
    mpz_clear(result);
    puts("public API checks passed");
    return 0;
}
