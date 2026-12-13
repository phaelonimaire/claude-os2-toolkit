#!/usr/bin/env python3
"""os2logo_decode.py — decode an OS/2 boot logo (\\OS2LOGO / .LGO) to PPM.

Format (verified 2026-08-16 against the shipped WSeB CP2 \\OS2LOGO, decoded and
visually confirmed; matches the description on the Just Solve the File Format
Problem wiki, "OS/2 Boot Logo"):

  +0x00  4 x { offset:u32le, length:u32le }   one pair per EGA bit-plane,
                                              planes stored back-to-back, the
                                              last pair ending exactly at EOF
                                              (32-byte header; plane 0's offset
                                              is therefore always 0x20)
  data   each plane compressed with EXEPACK2 — the *identical* algorithm to LX
         ITERDATA2 page compression; sym2map.LXImage._decompress (this kit's port of
         lx_decompress_page) decodes it unmodified.

  A decompressed plane is W*H/8 bytes: 38400 = 640x480 (Warp 4 / WSeB, full
  screen — measured on two WSeB-vintage files in the project where this
  tool was first written; one distinct file was available when it entered this kit) or, per PMView's LGO
  documentation, 32000 = 640x400 on Warp 3, whose image is 80 scanlines short
  of the 640x480 boot mode because that band is reserved for copyright text.
  **No Warp 3 file has been decoded, so the 640x400 case is documentation, not
  measurement** — hence --warp3 rather than a guess (see below).
  16 colors, standard EGA palette, no palette stored in the file.
  Plane order 0..3 = B, G, R, intensity (consistent with the decoded WSeB
  logo's colors; only ~4% of that image's pixels can distinguish a B<->R swap,
  so treat as supported, not proven). The boot video mode either way is BIOS
  mode 0x12 (640x480x16) — the mode the kernel's dologo hardware gate verifies.

  Dimensions are NOT auto-detected. The decompressor returns a fixed-size
  zero-filled buffer, so the true produced length is unavailable, and a
  trailing-zero heuristic cannot distinguish a genuine 640x400 plane from a
  640x480 plane whose bottom band is black — measured: blanking the real WSeB
  logo's bottom 80 rows makes such a heuristic report 640x400 and silently
  truncate 80 rows of real image. Default is 640x480 (decoding a 640x400 image
  as 480 appends a black band; the converse destroys content); pass --warp3
  for 640x400.

  What is NOT checked: damage inside a plane. The format carries no checksum,
  and the decompressor zero-fills a short stream without saying how much it
  produced, so a corrupted plane decodes to a damaged image with no error. A
  plane that decodes to nothing at all is refused (exit 1, no image written).

Usage: os2logo_decode.py [--warp3] OS2LOGO [out.ppm]
"""
import struct, sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sym2map

EGA = [(0,0,0),(0,0,170),(0,170,0),(0,170,170),(170,0,0),(170,0,170),
       (170,85,0),(170,170,170),(85,85,85),(85,85,255),(85,255,85),
       (85,255,255),(255,85,85),(255,85,255),(255,255,85),(255,255,255)]

def main():
    argv = [a for a in sys.argv[1:] if a != '--warp3']
    warp3 = '--warp3' in sys.argv
    if not argv:
        sys.exit(__doc__)
    src = argv[0]
    data = open(src, 'rb').read()
    # Honest failure on anything that is not this format (c-guide.md Rule 2.1):
    # the 32-byte header is the format's own documented minimum, and it is the
    # same >=32 check the kernel's syiBlastLogo applies before trusting a file.
    if len(data) < 32:
        sys.exit(f"{src}: {len(data)} bytes — too short to hold the 32-byte header")
    hdr = struct.unpack('<8I', data[:32])
    pairs = [(hdr[i], hdr[i+1]) for i in range(0, 8, 2)]
    if pairs[0][0] != 0x20:
        sys.exit(f"{src}: first plane offset is {pairs[0][0]:#x}, expected 0x20 "
                 "— not an OS/2 boot logo")
    for i in range(3):
        if pairs[i][0] + pairs[i][1] != pairs[i+1][0]:
            sys.exit(f"{src}: plane {i} does not end where plane {i+1} begins "
                     "— header inconsistent")
    if pairs[3][0] + pairs[3][1] != len(data):
        sys.exit(f"{src}: planes end at {pairs[3][0]+pairs[3][1]:#x} but the file "
                 f"is {len(data):#x} bytes — header inconsistent")

    W, H = (640, 400) if warp3 else (640, 480)
    need = W * H // 8
    planes = [sym2map.LXImage._decompress(None, data[o:o+l], need)
              for o, l in pairs]
    # The decompressor zero-fills and stops silently on a truncated or
    # overlong stream, so a short plane cannot be detected by length. Refuse
    # the one thing that IS observable - a plane that decoded to nothing -
    # rather than writing a confident black image and reporting success.
    empty = [i for i, p in enumerate(planes) if not bytes(p).rstrip(b'\x00')]
    if empty:
        sys.exit(f"{src}: plane(s) {empty} decompressed to all zeros - corrupt "
                 "input, or not this format; no image written")
    if not warp3:
        tail = max(len(bytes(p)[32000:].rstrip(b'\x00')) for p in planes)
        if tail == 0:
            print("note: bottom 80 scanlines are empty in every plane — this "
                  "may be a Warp 3 (640x400) logo; re-run with --warp3 if the "
                  "output has an unexpected black band", file=sys.stderr)
    out = bytearray()
    for y in range(H):
        for x in range(W):
            byte, bit = y*(W//8) + x//8, 7 - (x % 8)
            v = 0
            for pl in range(4):
                v |= ((planes[pl][byte] >> bit) & 1) << pl
            out += bytes(EGA[v])
    dest = argv[1] if len(argv) > 1 else 'os2logo.ppm'
    with open(dest, 'wb') as f:
        f.write(b'P6\n%d %d\n255\n' % (W, H) + out)
    print(f"{src}: {W}x{H} ({'--warp3' if warp3 else 'default'}), planes "
          f"{[hex(l) for _, l in pairs]} -> {dest}")

if __name__ == '__main__':
    main()
