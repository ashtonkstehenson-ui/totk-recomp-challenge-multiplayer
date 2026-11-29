/* Encode the edited BFRES body using the MeshCodec payload settings. */
#define ZSTD_STATIC_LINKING_ONLY
#include <zstd.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

static int ok(size_t value) {
    if (!ZSTD_isError(value)) return 1;
    fprintf(stderr, "%s\n", ZSTD_getErrorName(value));
    return 0;
}

int wmain(int argc, wchar_t **argv) {
    if (argc != 3) return 2;
    FILE *input = _wfopen(argv[1], L"rb");
    if (!input) return 1;
    if (fseek(input, 0, SEEK_END)) return 1;
    long size = ftell(input);
    if (size <= 0 || size > 16 * 1024 * 1024) return 1;
    rewind(input);
    unsigned char *raw = malloc(size);
    size_t capacity = ZSTD_compressBound(size);
    unsigned char *encoded = malloc(capacity);
    ZSTD_CCtx *z = ZSTD_createCCtx();
    if (!raw || !encoded || !z || fread(raw, 1, size, input) != (size_t)size) return 1;
    fclose(input);
    if (!ok(ZSTD_CCtx_setParameter(z, ZSTD_c_format, ZSTD_f_zstd1_magicless)) ||
        !ok(ZSTD_CCtx_setParameter(z, ZSTD_c_compressionLevel, 8)) ||
        !ok(ZSTD_CCtx_setParameter(z, ZSTD_c_contentSizeFlag, 0)) ||
        !ok(ZSTD_CCtx_setParameter(z, ZSTD_c_useRowMatchFinder, ZSTD_ps_disable)) ||
        !ok(ZSTD_CCtx_setParameter(z, ZSTD_c_blockSplitterLevel, 1)) ||
        !ok(ZSTD_CCtx_setPledgedSrcSize(z, size))) return 1;
    size_t length = ZSTD_compress2(z, encoded, capacity, raw, size);
    if (!ok(length)) return 1;
    FILE *out = _wfopen(argv[2], L"wb");
    if (!out || fwrite(encoded, 1, length, out) != length || fclose(out)) return 1;
    ZSTD_freeCCtx(z);
    free(encoded);
    free(raw);
    return 0;
}
