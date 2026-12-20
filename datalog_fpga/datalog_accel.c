/* datalog_accel.c -- software model of the recursive-Datalog accelerator.
 *
 * Not a mock: it computes the answer the hardware must compute AND counts the
 * cycles that hardware would take, from the same generated topology header the
 * RTL includes. Two things therefore become checkable before synthesis:
 *
 *   1. the fixpoint. Semi-naive closure of R := R | (R o A) is compared to the
 *      naive triple loop, and mismatches are reported, not hidden.
 *   2. the partition. Rows of the relation live in host memory; a round streams
 *      the next DL_ROWS of them into DL_ROWS banks, one row per bank, and the
 *      generated assignment says which worker owns which bank. A round ends at the
 *      slowest worker, so an assignment that leaves one worker a long queue of
 *      expensive rows costs cycles that a balanced one does not. Rows are not
 *      uniform -- a row whose target has many outgoing arcs costs more join
 *      steps -- and a worker that jumps between non-adjacent banks pays a bank
 *      switch, which is the real price of balancing.
 *
 * So three policies, one of which must win per shape and not in general:
 *     up     contiguous blocks: maximal locality, and the expensive tail of the
 *            queue lands on the last worker;
 *     down   round robin one row at a time: balance by construction, and a
 *            bank switch on every single row;
 *     chunk  runs of RUN consecutive rows handed round robin: locality that
 *            survives inside a run, balance that survives across runs.
 *
 * Build and run:
 *     cc -O2 -Isrc -o dl datalog_accel.c && ./dl tests/tc.dl
 * Exit status is non-zero if any policy computes the wrong closure.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "datalog_topology.h"

#define MAXN    512
#define MAXARC  (MAXN * MAXN)
#define MAXROWS (MAXARC)

#define NW 32                  /* worker array size */
#ifndef SWITCH_PENALTY
#define SWITCH_PENALTY 2       /* cycles lost when a worker changes bank */
#endif

typedef struct { int x, y; } Pair;

static Pair arc[MAXARC];
static int  narc;
static int  nnode;

static Pair  rel[MAXROWS];     /* the relation: rows of the recursive predicate */
static int   nrel;
static char  seen[MAXN][MAXN];

static int  outdeg[MAXN];      /* join work per row group */
static Pair batch[DL_ROWS];
static int  nbatch;

static int mark(int x, int y) {
    if (x < 0 || y < 0 || x >= MAXN || y >= MAXN) return 0;
    if (seen[x][y]) return 0;
    seen[x][y] = 1;
    return 1;
}

/* rows whose source is x exist in the delta; join them against the arc index */
static int join_row(Pair r, Pair *out, int cap) {
    int i, n = 0;
    for (i = 0; i < narc && n < cap; i++)
        if (arc[i].x == r.y) { out[n].x = r.x; out[n].y = arc[i].y; n++; }
    return n;
}

/* one round: stream the next DL_ROWS rows into banks, run W workers, barrier.
 * Returns the cycles of the slowest worker (the round's latency). */
static long one_round(const int *bank_worker, int W, int *added) {
    static Pair cand[NW][MAXARC];
    static int  ncand[NW];
    long work[NW];
    int last_bank[NW];
    int w, b, i;

    for (w = 0; w < NW; w++) { ncand[w] = 0; work[w] = 0; last_bank[w] = -1; }
    *added = 0;

    for (b = 0; b < nbatch; b++) {
        int owner = bank_worker[b];
        if (owner < 0 || owner >= W) continue;
        if (last_bank[owner] >= 0 && b != last_bank[owner] + 1)
            work[owner] += SWITCH_PENALTY;          /* non-consecutive bank */
        last_bank[owner] = b;
        work[owner] += 1 + outdeg[batch[b].y];      /* scan + join steps */
        {
            int n = join_row(batch[b], cand[owner] + ncand[owner],
                             MAXARC - ncand[owner]);
            ncand[owner] += n;
        }
    }

    for (w = 0; w < W; w++)
        for (i = 0; i < ncand[w]; i++)
            if (mark(cand[w][i].x, cand[w][i].y)) {
                if (nrel < MAXROWS) rel[nrel++] = cand[w][i];
                (*added)++;
            }

    {   long slow = 0;
        for (w = 0; w < W; w++) if (work[w] > slow) slow = work[w];
        return slow;
    }
}

static long fixpoint(const int *bank_worker, int W, int *rows_out) {
    long cycles = 0;
    int rounds = 0, added, i;

    memset(seen, 0, sizeof seen);
    nrel = 0;
    for (i = 0; i < narc; i++)
        if (mark(arc[i].x, arc[i].y)) rel[nrel++] = arc[i];

    {   int head = 0, pending = 1;
        while (pending) {                   /* rows streamed until none is left */
            nbatch = 0;
            while (head < nrel && nbatch < DL_ROWS) batch[nbatch++] = rel[head++];
            added = 0;
            if (nbatch > 0) { cycles += one_round(bank_worker, W, &added); rounds++; }
            pending = (head < nrel) || (added > 0) || (nbatch > 0);
            if (rounds > 4096) break;
        }
    }
    *rows_out = nrel;
    return cycles;
}

static int load(const char *path) {
    FILE *f = fopen(path, "r");
    char line[8192];
    if (!f) { fprintf(stderr, "cannot open %s\n", path); return -1; }
    narc = 0; nnode = 0;
    memset(outdeg, 0, sizeof outdeg);
    while (fgets(line, sizeof line, f)) {
        const char *p = line;
        while ((p = strstr(p, "arc(")) != NULL) {
            int a, b;
            if (sscanf(p + 4, "%d,%d", &a, &b) == 2) {
                if (narc < MAXARC) { arc[narc].x = a; arc[narc].y = b; narc++; }
                if (a + 1 > nnode) nnode = a + 1;
                if (b + 1 > nnode) nnode = b + 1;
                if (a >= 0 && a < MAXN) outdeg[a]++;
            }
            p += 4;
        }
    }
    fclose(f);
    return narc;
}

/* LPT (Graham 1969) over the round's row costs: longest first, least-loaded
 * worker first. The cost of a row is 1 + out-degree of its target, the same unit
 * one_round() charges, so the schedule optimises the thing it is scored on. */
static int lpt_map[DL_ROWS];

static void build_lpt_map(int W) {
    long load[NW];
    int order[DL_ROWS], b, n = 0, k, j;
    for (b = 0; b < NW; b++) load[b] = 0;
    /* rows are the arcs; cost comes from the target's out-degree */
    for (b = 0; b < narc && b < DL_ROWS; b++) order[n++] = b;
    for (k = 1; k < n; k++) {                      /* insertion sort, descending */
        int key = order[k], j2 = k - 1;
        while (j2 >= 0 && (1 + outdeg[arc[order[j2]].y]) < (1 + outdeg[arc[key].y])) {
            order[j2 + 1] = order[j2]; j2--;
        }
        order[j2 + 1] = key;
    }
    for (b = n; b < DL_ROWS; b++) order[b] = b, n = b + 1;
    for (k = 0; k < DL_ROWS; k++) {
        int row = order[k];
        int best = 0;
        long c = 1 + ((row < narc) ? outdeg[arc[row].y] : 0);
        for (j = 1; j < W; j++) if (load[j] < load[best]) best = j;
        lpt_map[row] = best;
        load[best] += c;
    }
}

static void naive_closure(char close[MAXN][MAXN]) {
    int i, j, k;
    memset(close, 0, (size_t)MAXN * MAXN);
    for (i = 0; i < narc; i++) close[arc[i].x][arc[i].y] = 1;
    for (k = 0; k < nnode; k++)
        for (i = 0; i < nnode; i++)
            if (close[i][k])
                for (j = 0; j < nnode; j++)
                    if (close[k][j]) close[i][j] = 1;
}

int main(int argc, char **argv) {
    const char *prog = argc > 1 ? argv[1] : "tests/tc.dl";
    static char close[MAXN][MAXN];
    /* Four policies. `lpt` is the one the published systems actually ship: an
     * offline schedule computed from the workload (Muri's balanced partitioning,
     * GraphScale's channel assignment), then loaded as a map -- which is why the
     * RTL takes the map as a data port and not as a formula. Its honest price is
     * stated where it is measured: an offline pass, and a scatter that costs bank
     * switches. */
    const char *names[4] = {"up", "down", "chunk", "lpt"};
    static const int *pol[4];
    int nargs = 4;
    pol[0] = dl_bank_worker_up;
    pol[1] = dl_bank_worker_down;
    pol[2] = dl_bank_worker_chunk;
    pol[3] = lpt_map;
    int bad = 0, policy, x, y;

    if (load(prog) < 0) return 2;
    naive_closure(close);
    build_lpt_map(DL_WORKERS);

    printf("nodes %d arcs %d banks %d workers %d\n",
           nnode, narc, DL_ROWS, DL_WORKERS);
    printf("%-6s %8s %10s %12s\n", "policy", "rows", "cycles", "mismatches");
    for (policy = 0; policy < nargs; policy++) {
        int rows = 0, miss = 0;
        long cycles = fixpoint(pol[policy], DL_WORKERS, &rows);
        for (x = 0; x < nnode; x++)
            for (y = 0; y < nnode; y++)
                if (close[x][y] && !seen[x][y]) miss++;
        printf("%-6s %8d %10ld %12d\n", names[policy], rows, cycles, miss);
        if (miss) bad = 1;
    }
    {   int npairs = 0;
        for (x = 0; x < nnode; x++)
            for (y = 0; y < nnode; y++) npairs += close[x][y];
        printf("closure_pairs %d\n", npairs);
    }
    printf("%s\n", bad ? "FAIL" : "PASS");
    return bad;
}
