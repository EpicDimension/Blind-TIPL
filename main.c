#include <stdio.h>
#include "pid.h"
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static int decimal(const char *s)
{
    if (!*s) return 0;
    for (; *s; ++s) if (*s < '0' || *s > '9') return 0;
    return 1;
}

static int limits(pid_limits *l, char **args)
{
    unsigned i;
    for (i = 0; i < 4; ++i) {
        if (!strcmp(args[i], "-")) continue;
        if (!decimal(args[i])) return 0;
        errno = 0; l->value[i] = strtoul(args[i], NULL, 10);
        if (errno == ERANGE || (i == PID_VARIABLES && !l->value[i])) return 0;
        l->mask |= 1u << i;
    }
    return 1;
}

static int event(int kind, const pid_row *row, void *context)
{
    int *first = context;
    unsigned role, i;
    if (!*first) putchar(',');
    *first = 0;
    if (kind == -1) fputs("[-1,null]", stdout);
    else {
        printf("[%d,[", kind);
        for (role = 0; role < 3; ++role) {
            if (role) putchar(',');
            putchar('[');
            for (i = 0; i < row->size[role]; ++i) {
                if (i) putchar(',');
                printf("%lu", row->variable[role][i]);
            }
            putchar(']');
        }
        fputs("]]", stdout);
    }
    return ferror(stdout) != 0;
}

static int request(int argc, char **argv)
{
    pid_limits source = {{0, 0, 0, 0}, 0}, target = {{0, 0, 0, 0}, 0};
    mpz_t n, result;
    int translate, status, first = 1;
    translate = argc && !strcmp(argv[0], "translate");
    if (argc < 2 || (!translate && strcmp(argv[0], "decode"))
            || (argc != 2 && argc != 6 && !(translate && argc == 10))
            || !decimal(argv[1]) || (argc >= 6 && !limits(&source, argv + 2))
            || (argc == 10 && !limits(&target, argv + 6))) {
        fputs("invalid command or limits\n", stderr); puts("null"); return 1;
    }
    mpz_init(n); mpz_init(result);
    status = mpz_set_str(n, argv[1], 10) || mpz_sgn(n) <= 0 ? PID_INVALID : PID_OK;
    if (!status && translate) {
        status = pid_translate(result, n, &source, &target);
        if (!status) { mpz_out_str(stdout, 10, result); putchar('\n'); }
    } else if (!status) {
        putchar('[');
        status = pid_decode(n, &source, event, &first);
        puts("]");
    }
    if (status) {
        fprintf(stderr, "%s\n", pid_error(status));
        if (translate || mpz_sgn(n) <= 0) puts("null");
    }
    mpz_clear(n); mpz_clear(result);
    return status || fflush(stdout) == EOF ? 1 : 0;
}

static int batch(void)
{
    char *line = NULL;
    size_t used = 0, capacity = 0;
    int ch, failed = 0;
    do {
        ch = getchar();
        if (ch != '\n' && ch != EOF) {
            if (used + 1 >= capacity) {
                char *next;
                size_t count = capacity ? capacity * 2 : 256;
                if (count < capacity || count > SIZE_MAX / 2) { free(line); return 1; }
                next = realloc(line, count);
                if (!next) { free(line); return 1; }
                line = next; capacity = count;
            }
            line[used++] = (char)ch;
        } else if (used) {
            char *args[11], *token;
            int count = 0;
            line[used] = 0;
            token = strtok(line, " \t\r");
            while (token && count < 11) { args[count++] = token; token = strtok(NULL, " \t\r"); }
            if (count) failed |= request(count, args);
            used = 0;
        }
    } while (ch != EOF);
    free(line);
    return failed || ferror(stdin) || ferror(stdout) ? 1 : 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--batch")) return batch();
    if (argc < 2 || !strcmp(argv[1], "--help")) {
        fputs("pid decode PID [DEPTH DELTAS VARIABLES CHILDREN]\n"
              "pid translate PID [SRC4 [DST4]]\n"
              "pid --batch\nUse - for an unlimited bound. Output: JSON events or decimal PID.\n", stdout);
        return argc < 2 ? 1 : 0;
    }
    return request(argc - 1, argv + 1);
}
