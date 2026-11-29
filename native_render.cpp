// Premultiplied BGRA source-over for disjoint horizontal strips on Windows x64.
#include <cstdint>
#include <cstring>
#include <emmintrin.h>

static inline __m128i multiply_255(__m128i values, __m128i factors)
{
    const __m128i product = _mm_mullo_epi16(values, factors);
    const __m128i rounded = _mm_add_epi16(product, _mm_set1_epi16(128));
    return _mm_srli_epi16(_mm_add_epi16(rounded, _mm_srli_epi16(product, 8)), 8);
}

static inline __m128i compose_two(__m128i src, __m128i dst)
{
    const __m128i rgb_alpha = _mm_shufflehi_epi16(
        _mm_shufflelo_epi16(src, _MM_SHUFFLE(3, 3, 3, 3)), _MM_SHUFFLE(3, 3, 3, 3));
    return _mm_add_epi16(src, multiply_255(dst, _mm_sub_epi16(_mm_set1_epi16(255), rgb_alpha)));
}

static inline unsigned byte_scale(unsigned value, unsigned factor)
{
    const unsigned product = value * factor;
    return (product + (product >> 8) + 128) >> 8;
}

static void blend(std::uint32_t *dest, const std::uint32_t *source, int count, unsigned opacity)
{
    const __m128i zero = _mm_setzero_si128();
    const __m128i opacity16 = _mm_set1_epi16(static_cast<short>(opacity));
    const __m128i alpha_mask = _mm_set1_epi32(static_cast<int>(0xff000000u));
    int i = 0;
    for (; i + 4 <= count; i += 4) {
        const __m128i in = _mm_loadu_si128(reinterpret_cast<const __m128i *>(source + i));
        const __m128i a = _mm_and_si128(in, alpha_mask);
        if (_mm_movemask_epi8(_mm_cmpeq_epi32(a, zero)) == 0xffff)
            continue;
        if (opacity == 255 && _mm_movemask_epi8(_mm_cmpeq_epi32(a, alpha_mask)) == 0xffff) {
            _mm_storeu_si128(reinterpret_cast<__m128i *>(dest + i), in);
            continue;
        }
        __m128i src0 = _mm_unpacklo_epi8(in, zero);
        __m128i src1 = _mm_unpackhi_epi8(in, zero);
        if (opacity < 255) {
            src0 = multiply_255(src0, opacity16);
            src1 = multiply_255(src1, opacity16);
        }
        const __m128i out = _mm_loadu_si128(reinterpret_cast<const __m128i *>(dest + i));
        const __m128i out0 = compose_two(src0, _mm_unpacklo_epi8(out, zero));
        const __m128i out1 = compose_two(src1, _mm_unpackhi_epi8(out, zero));
        _mm_storeu_si128(reinterpret_cast<__m128i *>(dest + i), _mm_packus_epi16(out0, out1));
    }
    for (; i < count; ++i) {
        const auto s = source[i];
        const auto d = dest[i];
        const auto inverse = 255 - byte_scale(s >> 24, opacity);
        std::uint32_t result = 0;
        for (int shift = 0; shift < 32; shift += 8) {
            const unsigned channel = byte_scale((s >> shift) & 255, opacity)
                                   + byte_scale((d >> shift) & 255, inverse);
            result |= channel << shift;
        }
        dest[i] = result;
    }
}

extern "C" __declspec(dllexport)
void udraw_composite(std::uint32_t *dest, const std::uint32_t *const *sources,
                     const unsigned *opacities, int layers, int stride,
                     int left, int top, int width, int rows)
{
    for (int y = top; y < top + rows; ++y) {
        for (int x = left; x < left + width; x += 512) {
            const int remaining = left + width - x;
            const int count = remaining < 512 ? remaining : 512;
            const auto offset = static_cast<std::size_t>(y) * stride + x;
            auto *out = dest + offset;
            const auto bytes = static_cast<std::size_t>(count) * sizeof(*out);
            const bool copy_base = opacities[0] == 255;
            if (copy_base)
                std::memcpy(out, sources[0] + offset, bytes);
            else
                std::memset(out, 0, bytes);
            for (int layer = copy_base ? 1 : 0; layer < layers; ++layer)
                blend(out, sources[layer] + offset, count, opacities[layer]);
        }
    }
}
