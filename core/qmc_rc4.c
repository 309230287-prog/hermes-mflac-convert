/* QMC2 RC4 变体解密（长密钥 >300 字节），按 unlock-music 参考实现移植 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

static uint32_t g_hash;
static uint8_t g_key[1024];
static int g_n;
static uint8_t g_s0[1024];

static void hash_base(void) {
    uint32_t h = 1;
    for (int i = 0; i < g_n; i++) {
        uint8_t v = g_key[i];
        if (v == 0) continue;
        uint32_t nh = (uint32_t)(h * (uint32_t)v);
        if (nh == 0 || nh <= h) break;
        h = nh;
    }
    g_hash = h;
}

static uint64_t seg_key(uint64_t id, uint32_t seed) {
    if (seed == 0) return 0;
    double d = (double)g_hash / ((double)((id + 1) * (uint64_t)seed)) * 100.0;
    if (d <= 0) return 0;
    return (uint64_t)d;
}

static inline uint8_t next_byte(uint8_t *s, int *pj, int *pk) {
    int n = g_n;
    int j = (*pj + 1) % n;
    int k = (s[j] + *pk) % n;
    uint8_t t = s[j]; s[j] = s[k]; s[k] = t;
    *pj = j; *pk = k;
    return s[(s[j] + s[k]) % n];
}

int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "usage: %s key.bin in out\n", argv[0]); return 1; }
    FILE *fk = fopen(argv[1], "rb");
    if (!fk) { perror("key"); return 1; }
    g_n = (int)fread(g_key, 1, sizeof(g_key), fk);
    fclose(fk);
    printf("key bytes: %d\n", g_n);

    /* S 初始化 */
    for (int i = 0; i < g_n; i++) g_s0[i] = (uint8_t)(i & 0xFF);
    int j = 0;
    for (int i = 0; i < g_n; i++) {
        j = (j + g_s0[i] + g_key[i]) % g_n;
        uint8_t t = g_s0[i]; g_s0[i] = g_s0[j]; g_s0[j] = t;
    }
    hash_base();
    printf("hash: %u\n", g_hash);

    FILE *fi = fopen(argv[2], "rb");
    FILE *fo = fopen(argv[3], "wb");
    if (!fi || !fo) { perror("io"); return 1; }
    fseek(fi, 0, SEEK_END);
    long total = ftell(fi);
    fseek(fi, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)total);
    if (fread(buf, 1, (size_t)total, fi) != (size_t)total) { perror("read"); return 1; }
    fclose(fi);

    const int FIRST = 0x80, OTHER = 0x1400;
    long i = 0, left = total;
    long long off = 0;

    if (off < FIRST) {
        long step = left < (FIRST - off) ? left : (FIRST - off);
        for (long x = 0; x < step; x++) {
            uint32_t k1 = g_key[(off + x) % g_n];
            buf[x] ^= g_key[seg_key((uint64_t)(off + x), k1) % (uint64_t)g_n];
        }
        i += step; left -= step; off += step;
    }

    uint8_t *s = malloc(sizeof(g_s0));
    while (left > 0) {
        long seg_off = (long)(off % OTHER);
        uint64_t sid = (uint64_t)(off / OTHER);
        long step = left < (OTHER - seg_off) ? left : (OTHER - seg_off);
        long discard = (long)(seg_key(sid, g_key[sid & 0x1FF]) & 0x1FF) + seg_off;
        memcpy(s, g_s0, g_n);
        int jj = 0, kk = 0;
        for (long d = 0; d < discard; d++) next_byte(s, &jj, &kk);
        for (long x = 0; x < step; x++) buf[i + x] ^= next_byte(s, &jj, &kk);
        i += step; left -= step; off += step;
    }

    if (fwrite(buf, 1, (size_t)total, fo) != (size_t)total) { perror("write"); return 1; }
    fclose(fo);
    printf("done: %ld bytes, head=%02x %02x %02x %02x\n", total, buf[0], buf[1], buf[2], buf[3]);
    return 0;
}
