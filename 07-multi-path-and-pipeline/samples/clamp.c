/*
 * clamp.c - C helper called FROM assembly (array_stats.s).
 * Keeps a score inside 0..100.
 */
int clamp_score(int v)
{
    if (v < 0)   return 0;
    if (v > 100) return 100;
    return v;
}
