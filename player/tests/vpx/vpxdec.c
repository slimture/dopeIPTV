/* What the tests need from vpxdec, for computers that only have the library libvpx
 * (Homebrew). Reads IVF on stdin, writes the pictures raw on stdout, and stops at the
 * first error. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vpx/vp8dx.h>
#include <vpx/vpx_decoder.h>

static void show(vpx_codec_ctx_t *codec) {
    vpx_codec_iter_t at = NULL;
    vpx_image_t *image;
    while ((image = vpx_codec_get_frame(codec, &at)))
        for (int plane = 0; plane < 3; plane++) {
            int right = plane ? image->x_chroma_shift : 0, down = plane ? image->y_chroma_shift : 0;
            size_t width = (image->d_w + right) >> right, height = (image->d_h + down) >> down;
            size_t bytes = image->fmt & VPX_IMG_FMT_HIGHBITDEPTH ? 2 : 1;
            for (size_t y = 0; y < height; y++)
                fwrite(image->planes[plane] + (ptrdiff_t)y * image->stride[plane], bytes, width, stdout);
        }
}

int main(void) {
    uint8_t head[32];
    if (fread(head, 1, 32, stdin) != 32) return 1;
    vpx_codec_ctx_t codec;
    vpx_codec_iface_t *kind = memcmp(head + 8, "VP80", 4) ? vpx_codec_vp9_dx() : vpx_codec_vp8_dx();
    if (vpx_codec_dec_init(&codec, kind, NULL, 0)) return 1;
    while (fread(head, 1, 12, stdin) == 12) {
        uint32_t size = head[0] | head[1] << 8 | head[2] << 16 | (uint32_t)head[3] << 24;
        uint8_t *data = malloc(size + 1);
        if (!data || fread(data, 1, size, stdin) != size) return 1;
        if (vpx_codec_decode(&codec, data, size, NULL, 0)) {
            const char *why = vpx_codec_error_detail(&codec);
            fprintf(stderr, "%s: %s\n", vpx_codec_error(&codec), why ? why : "");
            fflush(stdout);
            return 1;
        }
        show(&codec);
        free(data);
    }
    vpx_codec_decode(&codec, NULL, 0, NULL, 0);
    show(&codec);
    return 0;
}
