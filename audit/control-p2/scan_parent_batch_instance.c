/* Independent C99 line-numbered scanner for Alibaba v2018 batch_instance.csv.
 *
 * Reads raw CSV bytes from stdin (14 columns per line), counts every 1-based
 * CSV record number (NR), verifies 14-column width across the entire parent
 * table, and extracts every row matching argv[1] (e.g. "m_384" in 0-based
 * column 7) to:
 *   argv[2]: numbered 15-column CSV ("<NR>,<14 original columns>\n")
 *   argv[3]: unnumbered 14-column CSV ("<14 original columns>\n")
 * Prints a machine-readable JSON summary on stdout.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define READ_CHUNK (4u * 1024u * 1024u)

static long long parse_int_slice(const char *s, size_t n) {
    if (n == 0) {
        return -1;
    }
    long long sign = 1;
    size_t i = 0;
    if (s[0] == '-') {
        sign = -1;
        i = 1;
        if (n == 1) {
            return -1;
        }
    }
    long long val = 0;
    for (; i < n; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (c < '0' || c > '9') {
            return -1;
        }
        val = val * 10 + (long long)(c - '0');
    }
    return sign * val;
}

typedef struct {
    const char *target;
    size_t target_len;
    FILE *out_numbered;
    FILE *out_raw14;
    uint64_t total_rows;
    uint64_t malformed_rows;
    uint64_t first_malformed_nr;
    uint64_t matched_rows;
    uint64_t usable_rows;
    uint64_t nonpositive_start_rows;
    uint64_t inverted_end_rows;
    uint64_t first_matched_nr;
    uint64_t last_matched_nr;
} ScanState;

static int process_line(ScanState *st, const char *line, size_t len) {
    if (len > 0 && line[len - 1] == '\r') {
        --len;
    }
    st->total_rows += 1;
    uint64_t nr = st->total_rows;

    const char *col_start[15];
    size_t col_len[15];
    int col_idx = 0;
    const char *cur = line;
    const char *end = line + len;

    while (cur <= end) {
        const char *comma = (const char *)memchr(cur, ',', (size_t)(end - cur));
        if (comma == NULL) {
            if (col_idx < 15) {
                col_start[col_idx] = cur;
                col_len[col_idx] = (size_t)(end - cur);
            }
            col_idx += 1;
            break;
        }
        if (col_idx < 15) {
            col_start[col_idx] = cur;
            col_len[col_idx] = (size_t)(comma - cur);
        }
        col_idx += 1;
        cur = comma + 1;
    }

    if (col_idx != 14) {
        st->malformed_rows += 1;
        if (st->first_malformed_nr == 0) {
            st->first_malformed_nr = nr;
        }
        return 0;
    }

    if (col_len[7] == st->target_len &&
        memcmp(col_start[7], st->target, st->target_len) == 0) {
        st->matched_rows += 1;
        if (st->first_matched_nr == 0) {
            st->first_matched_nr = nr;
        }
        st->last_matched_nr = nr;

        long long start_t = parse_int_slice(col_start[5], col_len[5]);
        long long end_t = parse_int_slice(col_start[6], col_len[6]);
        if (start_t <= 0) {
            st->nonpositive_start_rows += 1;
        } else if (end_t > 0 && end_t < start_t) {
            st->inverted_end_rows += 1;
        } else {
            st->usable_rows += 1;
        }

        if (fprintf(st->out_numbered, "%" PRIu64 ",", nr) < 0 ||
            fwrite(line, 1, len, st->out_numbered) != len ||
            fputc('\n', st->out_numbered) == EOF) {
            return -1;
        }
        if (fwrite(line, 1, len, st->out_raw14) != len ||
            fputc('\n', st->out_raw14) == EOF) {
            return -1;
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: %s <machine_id> <out_numbered.csv> <out_raw14.csv>\n", argv[0]);
        return 2;
    }
    ScanState st;
    memset(&st, 0, sizeof(st));
    st.target = argv[1];
    st.target_len = strlen(argv[1]);
    st.out_numbered = fopen(argv[2], "wb");
    if (!st.out_numbered) {
        perror("fopen out_numbered");
        return 1;
    }
    st.out_raw14 = fopen(argv[3], "wb");
    if (!st.out_raw14) {
        perror("fopen out_raw14");
        fclose(st.out_numbered);
        return 1;
    }

    size_t cap = READ_CHUNK * 2u;
    char *buf = (char *)malloc(cap);
    if (!buf) {
        fprintf(stderr, "malloc failed\n");
        fclose(st.out_numbered);
        fclose(st.out_raw14);
        return 1;
    }

    size_t carry = 0;
    for (;;) {
        if (carry + READ_CHUNK > cap) {
            cap *= 2u;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) {
                fprintf(stderr, "realloc failed\n");
                free(buf);
                fclose(st.out_numbered);
                fclose(st.out_raw14);
                return 1;
            }
            buf = nb;
        }
        size_t n = fread(buf + carry, 1, READ_CHUNK, stdin);
        size_t avail = carry + n;
        size_t offset = 0;
        while (offset < avail) {
            const char *nl = (const char *)memchr(buf + offset, '\n', avail - offset);
            if (!nl) {
                break;
            }
            size_t len = (size_t)(nl - (buf + offset));
            if (process_line(&st, buf + offset, len) != 0) {
                perror("write failed");
                free(buf);
                fclose(st.out_numbered);
                fclose(st.out_raw14);
                return 1;
            }
            offset += len + 1u;
        }
        carry = avail - offset;
        if (carry > 0 && offset > 0) {
            memmove(buf, buf + offset, carry);
        }
        if (n == 0) {
            if (ferror(stdin)) {
                perror("fread stdin");
                free(buf);
                fclose(st.out_numbered);
                fclose(st.out_raw14);
                return 1;
            }
            break;
        }
    }

    if (carry > 0) {
        if (process_line(&st, buf, carry) != 0) {
            perror("write trailing line failed");
            free(buf);
            fclose(st.out_numbered);
            fclose(st.out_raw14);
            return 1;
        }
    }

    free(buf);
    if (fflush(st.out_numbered) != 0 || fclose(st.out_numbered) != 0 ||
        fflush(st.out_raw14) != 0 || fclose(st.out_raw14) != 0) {
        perror("close output");
        return 1;
    }

    printf(
        "{\"target_machine\":\"%s\",\"total_rows\":%" PRIu64
        ",\"malformed_rows\":%" PRIu64 ",\"first_malformed_nr\":%" PRIu64
        ",\"matched_rows\":%" PRIu64 ",\"usable_rows\":%" PRIu64
        ",\"nonpositive_start_rows\":%" PRIu64 ",\"inverted_end_rows\":%" PRIu64
        ",\"first_matched_nr\":%" PRIu64 ",\"last_matched_nr\":%" PRIu64 "}\n",
        st.target,
        st.total_rows,
        st.malformed_rows,
        st.first_malformed_nr,
        st.matched_rows,
        st.usable_rows,
        st.nonpositive_start_rows,
        st.inverted_end_rows,
        st.first_matched_nr,
        st.last_matched_nr);
    return 0;
}
