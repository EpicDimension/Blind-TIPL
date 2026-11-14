#ifndef PID_H
#define PID_H
#include <gmp.h>

/* C99. Limits absent from mask are unlimited; zero is a valid L/D/H bound. */
enum { PID_DEPTH, PID_DELTAS, PID_VARIABLES, PID_CHILDREN };
typedef struct { unsigned long value[4]; unsigned mask; } pid_limits;
typedef struct { unsigned size[3]; unsigned long variable[3][2]; } pid_row;
enum { PID_OK, PID_INVALID, PID_LIMIT, PID_OVERFLOW, PID_MEMORY, PID_CALLBACK };

/* kind: 0 ordinary, 1 CALL, -1 RETURN (row == NULL).
   Includes final implicit returns. Nonzero callback return stops decoding.
   Rows are borrowed, valid only during the callback. No Python/AST required. */
typedef int (*pid_emit)(int kind, const pid_row *row, void *context);
int pid_decode(const mpz_t pid, const pid_limits *limits, pid_emit emit, void *context);

/* NULL source/target means unlimited. Result unchanged on error; alias safe. */
int pid_translate(mpz_t result, const mpz_t pid,
                  const pid_limits *source, const pid_limits *target);
const char *pid_error(int status);
#endif
