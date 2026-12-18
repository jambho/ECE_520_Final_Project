#ifndef LATENCY_H
#define LATENCY_H

#include <stdint.h>

/* Measure and print the cost of reading the timer. Call once at boot. */
void latency_calibrate(void);

/* Run and print the micro-benchmarks. Returns the report text and its length.
 * Overwrites the PL config and the trading state; the caller must restore both. */
const char *latency_bench(uint32_t *len);

#endif
