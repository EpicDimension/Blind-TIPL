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

enum { REQUEST_ERROR = 1, OUTPUT_ERROR };
enum { DECODE_INLINE_CAPACITY = 8192, DECODE_MEMORY_CAPACITY = 4 * 1024 * 1024 };

typedef struct {
    FILE *spill;
    char *bytes;
    size_t used;
    size_t capacity;
    mpz_ptr remaining;
    const char *error;
    char initial[DECODE_INLINE_CAPACITY];
} DecodeOutput;

static int reject(const char *message)
{
    fprintf(stderr, "%s\n", message);
    puts("null");
    return fflush(stdout) == EOF || ferror(stdout) ? OUTPUT_ERROR : REQUEST_ERROR;
}

static char *variable_json(char *out, unsigned long value)
{
    char digits[sizeof(value) * CHAR_BIT];
    char *end = digits + sizeof(digits), *start = end;
    size_t length;
    do {
        *--start = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    length = (size_t)(end - start);
    memcpy(out, start, length);
    return out + length;
}

static int extend_output(DecodeOutput *output)
{
    if (!output->spill && output->capacity < DECODE_MEMORY_CAPACITY) {
        size_t capacity = output->capacity * 2;
        char *expanded;
        if (output->bytes == output->initial) {
            expanded = malloc(capacity);
            if (expanded) memcpy(expanded, output->initial, output->used);
        } else {
            expanded = realloc(output->bytes, capacity);
        }
        if (expanded) {
            output->bytes = expanded;
            output->capacity = capacity;
            return 0;
        }
    }
    /* Keep the existing buffer for disk I/O, even if growth failed. */
    if (!output->spill) output->spill = tmpfile();
    if (!output->spill ||
            fwrite(output->bytes, 1, output->used, output->spill) != output->used) {
        output->error = "could not stage decode output";
        return 1;
    }
    output->used = 0;
    return 0;
}

static int event(int kind, const pid_row *row, void *context)
{
    DecodeOutput *output = context;
    /* A row has at most six variable indices, plus delimiters. */
    char data[20 + 6 * sizeof(unsigned long) * CHAR_BIT], *end = data;
    size_t length;
    unsigned role, i;
    if (kind >= 0 && output->remaining) {
        if (!mpz_sgn(output->remaining)) {
            output->error = "instruction limit exceeded";
            return 1;
        }
        mpz_sub_ui(output->remaining, output->remaining, 1);
    }
    /* Each flush is followed by a row, so zero used bytes means the first row. */
    if (output->used) *end++ = ',';
    if (kind == -1) {
        memcpy(end, "[-1,null]", sizeof("[-1,null]") - 1);
        end += sizeof("[-1,null]") - 1;
    } else {
        *end++ = '[';
        *end++ = (char)('0' + kind);
        *end++ = ',';
        *end++ = '[';
        for (role = 0; role < 3; ++role) {
            if (role) *end++ = ',';
            *end++ = '[';
            for (i = 0; i < row->size[role]; ++i) {
                if (i) *end++ = ',';
                end = variable_json(end, row->variable[role][i]);
            }
            *end++ = ']';
        }
        *end++ = ']';
        *end++ = ']';
    }
    length = (size_t)(end - data);
    if (output->used + length > output->capacity && extend_output(output)) return 1;
    memcpy(output->bytes + output->used, data, length);
    output->used += length;
    return 0;
}

static int publish(DecodeOutput *output)
{
    FILE *spill = output->spill;
    size_t count;
    if (spill && (fwrite(output->bytes, 1, output->used, spill) != output->used
                  || fflush(spill) == EOF || fseek(spill, 0, SEEK_SET))) {
        return reject("could not stage decode output");
    }
    if (putchar('[') == EOF) return OUTPUT_ERROR;
    if (spill) {
        count = fread(output->bytes, 1, output->capacity, spill);
        while (count) {
            if (fwrite(output->bytes, 1, count, stdout) != count) return OUTPUT_ERROR;
            count = fread(output->bytes, 1, output->capacity, spill);
        }
        if (ferror(spill)) {
            fputs("could not read staged decode output\n", stderr);
            putchar('\n');
            return OUTPUT_ERROR;
        }
    } else if (fwrite(output->bytes, 1, output->used, stdout) != output->used) {
        return OUTPUT_ERROR;
    }
    return puts("]") == EOF ? OUTPUT_ERROR : 0;
}

static int decode_request(const mpz_t pid, const pid_limits *source, mpz_ptr limit)
{
    DecodeOutput output;
    int status;
    /* In V1 the PID is the instruction count, even with L/D/H bounds. */
    if (limit && (source->mask & (1u << PID_VARIABLES)) &&
            source->value[PID_VARIABLES] == 1) {
        if (mpz_cmp(pid, limit) > 0) return reject("instruction limit exceeded");
        limit = NULL;
    }
    output.spill = NULL;
    output.bytes = output.initial;
    output.used = 0;
    output.capacity = sizeof(output.initial);
    output.remaining = limit;
    output.error = NULL;
    status = pid_decode(pid, source, event, &output);
    if (status) status = reject(output.error ? output.error : pid_error(status));
    else status = publish(&output);
    if (output.spill) fclose(output.spill);
    if (output.bytes != output.initial) free(output.bytes);
    return status;
}

static int request(int argc, char **argv)
{
    pid_limits source = {{0, 0, 0, 0}, 0}, target = {{0, 0, 0, 0}, 0};
    const char *limit = NULL;
    mpz_t n, result;
    int translate, status;
    translate = argc && !strcmp(argv[0], "translate");
    if (argc >= 4 && !strcmp(argv[0], "decode")
            && !strcmp(argv[argc - 2], "--max-instructions")) {
        limit = argv[argc - 1];
        argc -= 2;
    }
    if (argc < 2 || (!translate && strcmp(argv[0], "decode"))
            || (argc != 2 && argc != 6 && !(translate && argc == 10))
            || !decimal(argv[1]) || (argc >= 6 && !limits(&source, argv + 2))
            || (argc == 10 && !limits(&target, argv + 6))
            || (limit && !decimal(limit))) {
        return reject("invalid command or limits");
    }
    if (limit && !limit[strspn(limit, "0")]) {
        /* Every valid PID has an instruction. Keep invalid PID precedence. */
        return reject(argv[1][strspn(argv[1], "0")] ?
                "instruction limit exceeded" : pid_error(PID_INVALID));
    }
    mpz_init(n); mpz_init(result);
    if (mpz_set_str(n, argv[1], 10) || mpz_sgn(n) <= 0) {
        status = reject(pid_error(PID_INVALID));
    } else if (translate) {
        status = pid_translate(result, n, &source, &target);
        if (status) status = reject(pid_error(status));
        else if (!mpz_out_str(stdout, 10, result) || putchar('\n') == EOF) status = OUTPUT_ERROR;
    } else {
        if (limit) mpz_set_str(result, limit, 10);
        status = decode_request(n, &source, limit ? result : NULL);
    }
    mpz_clear(n); mpz_clear(result);
    if (status == REQUEST_ERROR) return status;
    if (fflush(stdout) == EOF || ferror(stdout) || status == OUTPUT_ERROR) {
        fputs("could not write output\n", stderr);
        return OUTPUT_ERROR;
    }
    return status;
}

static int batch(void)
{
    char *line = NULL;
    size_t used = 0, capacity = 0;
    int ch, failed = 0, invalid = 0;
    do {
        ch = getchar();
        if (ch != '\n' && ch != EOF) {
            if (invalid || ch == '\0') {
                invalid = 1;
                continue;
            }
            if (used + 1 >= capacity) {
                char *next;
                size_t count = capacity ? capacity * 2 : 256;
                if (count < capacity || count > SIZE_MAX / 2) {
                    failed = reject("batch input line is too long");
                    break;
                }
                next = realloc(line, count);
                if (!next) {
                    failed = reject("could not allocate batch input line");
                    break;
                }
                line = next; capacity = count;
            }
            line[used++] = (char)ch;
        } else if (invalid) {
            failed = 1;
            if (reject("invalid command or limits") == OUTPUT_ERROR) break;
            invalid = 0;
            used = 0;
        } else if (used) {
            char *args[10], *token;
            int count = 0;
            line[used] = 0;
            token = strtok(line, " \t\r");
            while (token && count < 10) {
                args[count++] = token;
                token = strtok(NULL, " \t\r");
            }
            if (count) {
                int status = token ? reject("invalid command or limits") : request(count, args);
                if (status == OUTPUT_ERROR) { failed = 1; break; }
                failed |= status;
            }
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
        fputs("pid decode PID [DEPTH DELTAS VARIABLES CHILDREN] [--max-instructions N]\n"
              "pid translate PID [SRC4 [DST4]]\n"
              "pid --batch\nUse - for an unlimited bound. Output: JSON events or decimal PID.\n"
              "An instruction limit counts ordinary rows and CALLs, without RETURNs.\n", stdout);
        return argc < 2 ? 1 : 0;
    }
    return request(argc - 1, argv + 1) != 0;
}
