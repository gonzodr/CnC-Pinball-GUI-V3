"""A pygame-vaszon kikuldese nyers GLES2-vel, a kijelzo nativ felbontasara.

MIERT KELL EZ
-------------
A kabinet Pi 4-en (Raspberry Pi OS / Debian 13, Mesa 26.2, SDL 2.32.10,
vc4-kms-v3d) az SDL sajat rajzolasi utja NEM jut ki a kepernyore:

  - a glClear-alapu muveletek (sima szinkitoltes) LATSZANAK,
  - minden texturazott rajzolas - es a pygame nem-OPENGL set_mode()-ja
    pont ilyet hasznal belul (SDL window texture) - FEKETE marad.

Mereskeel igazolva: nyers GLES2-ben a shaderek leforditanak es linkelnek,
a viewport helyes, a textura-mintavetelezes glReadPixels-szel visszaolvasva
a helyes szint adja, es a kepernyon is megjelenik. Tehat nem a GPU es nem
a kijelzo hibas, hanem kizarolag az SDL textura-utja. Ez az osztaly azt
kerüli meg: a kesz vasznat magunk toltjuk fel egy GL texturaba es rajzoljuk
ki egy teljes kepernyos negyszogre.

Mellekhaszon: a 640x480-as vaszon igy a kijelzo teljes felbontasat kitolti.
Enelkul a kep egy kis foltkent ult volna a bal felso sarokban.

HASZNALAT
---------
A hivo nyit egy OPENGL|DOUBLEBUF|FULLSCREEN display-t a kijelzo nativ
meretevel, majd minden kepkockan present()-et hiv a sajat (offscreen)
vasznaval. A set_mode() altal visszaadott felszinre NEM szabad rajzolni.

Merve a Pi 4-en: 640x480-as vaszon teljes rajzolassal egyutt ~4,8 ms
kepkockankent (kb. 207 FPS), tehat boven elfer a 60 FPS-ben.
"""

import ctypes

import pygame

U = ctypes.c_uint

# GL allandok - azert vannak itt szamkent, hogy ne kelljen PyOpenGL fuggoseg.
_GL_FRAGMENT_SHADER = 0x8B30
_GL_VERTEX_SHADER = 0x8B31
_GL_COMPILE_STATUS = 0x8B81
_GL_LINK_STATUS = 0x8B82
_GL_TEXTURE_2D = 0x0DE1
_GL_TEXTURE0 = 0x84C0
_GL_RGBA = 0x1908
_GL_UNSIGNED_BYTE = 0x1401
_GL_FLOAT = 0x1406
_GL_TRIANGLE_STRIP = 0x0005
_GL_COLOR_BUFFER_BIT = 0x4000
_GL_TEXTURE_MIN_FILTER = 0x2801
_GL_TEXTURE_MAG_FILTER = 0x2800
_GL_TEXTURE_WRAP_S = 0x2802
_GL_TEXTURE_WRAP_T = 0x2803
_GL_NEAREST = 0x2600
_GL_LINEAR = 0x2601
_GL_CLAMP_TO_EDGE = 0x812F

# A vertex shader forditja meg a fuggolegest: a pygame felszin elso sora a
# FELSO, a GL texturae az ALSO. Igy a CPU-n nem kell tukrozni.
_VERTEX_SRC = (
    b"attribute vec2 a;"
    b"varying vec2 uv;"
    b"void main(){"
    b"  uv = vec2(a.x * 0.5 + 0.5, 0.5 - a.y * 0.5);"
    b"  gl_Position = vec4(a, 0.0, 1.0);"
    b"}"
)
_FRAGMENT_SRC = (
    b"precision mediump float;"
    b"varying vec2 uv;"
    b"uniform sampler2D t;"
    b"void main(){ gl_FragColor = texture2D(t, uv); }"
)


class GLPresenter:
    """Egy 640x480-as (vagy barmekkora) vasznat kuld ki teljes kepernyore."""

    def __init__(self, canvas_size, smooth=False, lib="libGLESv2.so.2"):
        self.gl = ctypes.CDLL(lib)
        gl = self.gl
        gl.glCreateShader.restype = U
        gl.glCreateProgram.restype = U
        gl.glGetAttribLocation.restype = ctypes.c_int
        gl.glGetUniformLocation.restype = ctypes.c_int

        self.width, self.height = int(canvas_size[0]), int(canvas_size[1])
        self.program = self._link(_VERTEX_SRC, _FRAGMENT_SRC)
        # Teljes kepernyos negyszog haromszog-szalagkent.
        self.verts = (ctypes.c_float * 8)(-1, -1, 1, -1, -1, 1, 1, 1)
        self.attr_pos = gl.glGetAttribLocation(U(self.program), b"a")
        self.uniform_tex = gl.glGetUniformLocation(U(self.program), b"t")

        self.texture = U(0)
        gl.glGenTextures(1, ctypes.byref(self.texture))
        gl.glBindTexture(U(_GL_TEXTURE_2D), self.texture)
        gl.glTexImage2D(
            U(_GL_TEXTURE_2D), 0, _GL_RGBA, self.width, self.height, 0,
            U(_GL_RGBA), U(_GL_UNSIGNED_BYTE), None,
        )
        szuro = _GL_LINEAR if smooth else _GL_NEAREST
        gl.glTexParameteri(U(_GL_TEXTURE_2D), U(_GL_TEXTURE_MIN_FILTER), szuro)
        gl.glTexParameteri(U(_GL_TEXTURE_2D), U(_GL_TEXTURE_MAG_FILTER), szuro)
        gl.glTexParameteri(U(_GL_TEXTURE_2D), U(_GL_TEXTURE_WRAP_S), _GL_CLAMP_TO_EDGE)
        gl.glTexParameteri(U(_GL_TEXTURE_2D), U(_GL_TEXTURE_WRAP_T), _GL_CLAMP_TO_EDGE)

    def _shader(self, src, kind):
        gl = self.gl
        sh = gl.glCreateShader(U(kind))
        gl.glShaderSource(U(sh), 1, (ctypes.c_char_p * 1)(ctypes.c_char_p(src)), None)
        gl.glCompileShader(U(sh))
        status = ctypes.c_int(0)
        gl.glGetShaderiv(U(sh), U(_GL_COMPILE_STATUS), ctypes.byref(status))
        if status.value != 1:
            log = ctypes.create_string_buffer(4096)
            gl.glGetShaderInfoLog(U(sh), 4096, None, log)
            raise RuntimeError(
                "GL shader forditasa sikertelen: " + log.value.decode("utf-8", "replace")
            )
        return sh

    def _link(self, vertex_src, fragment_src):
        gl = self.gl
        prog = gl.glCreateProgram()
        gl.glAttachShader(U(prog), U(self._shader(vertex_src, _GL_VERTEX_SHADER)))
        gl.glAttachShader(U(prog), U(self._shader(fragment_src, _GL_FRAGMENT_SHADER)))
        gl.glLinkProgram(U(prog))
        status = ctypes.c_int(0)
        gl.glGetProgramiv(U(prog), U(_GL_LINK_STATUS), ctypes.byref(status))
        if status.value != 1:
            log = ctypes.create_string_buffer(4096)
            gl.glGetProgramInfoLog(U(prog), 4096, None, log)
            raise RuntimeError(
                "GL program linkelese sikertelen: " + log.value.decode("utf-8", "replace")
            )
        return prog

    def present(self, canvas):
        """A vasznat felkuldi texturaba, kirajzolja, es cserel."""
        gl = self.gl
        data = pygame.image.tobytes(canvas, "RGBA")
        gl.glBindTexture(U(_GL_TEXTURE_2D), self.texture)
        gl.glTexSubImage2D(
            U(_GL_TEXTURE_2D), 0, 0, 0, self.width, self.height,
            U(_GL_RGBA), U(_GL_UNSIGNED_BYTE), data,
        )
        gl.glClearColor(*(ctypes.c_float(v) for v in (0.0, 0.0, 0.0, 1.0)))
        gl.glClear(U(_GL_COLOR_BUFFER_BIT))
        gl.glUseProgram(U(self.program))
        gl.glActiveTexture(U(_GL_TEXTURE0))
        gl.glBindTexture(U(_GL_TEXTURE_2D), self.texture)
        gl.glUniform1i(ctypes.c_int(self.uniform_tex), 0)
        gl.glEnableVertexAttribArray(U(self.attr_pos))
        gl.glVertexAttribPointer(
            U(self.attr_pos), 2, U(_GL_FLOAT), ctypes.c_ubyte(0), 0, self.verts
        )
        gl.glDrawArrays(U(_GL_TRIANGLE_STRIP), 0, 4)
        pygame.display.flip()


def native_display_size(fallback):
    """A kijelzo nativ meretet adja, vagy a megadott tartalekot.

    Mindket meretet ellenorzi: egy 0 magassagu valasz ervenytelen
    display-modot adna, es a nulla meretu ablak hibaja csak kesobb,
    a set_mode()-ban derulne ki."""
    try:
        meretek = pygame.display.get_desktop_sizes()
        if meretek and meretek[0][0] > 0 and meretek[0][1] > 0:
            return (int(meretek[0][0]), int(meretek[0][1]))
    except Exception:
        pass
    try:
        info = pygame.display.Info()
        if info.current_w > 0 and info.current_h > 0:
            return (int(info.current_w), int(info.current_h))
    except Exception:
        pass
    return fallback


def gl_path_needed():
    """True, ha a kabinet torott SDL textura-utjan vagyunk (kmsdrm).

    Az SDL a Pi-n magatol valaszt kmsdrm-et, ezert a tenylegesen hasznalt
    drivert kerdezzuk, nem az SDL_VIDEODRIVER kornyezeti valtozot."""
    try:
        return pygame.display.get_driver().lower() == "kmsdrm"
    except Exception:
        return False


def open_gl_display(canvas_size, smooth=True):
    """Megnyitja az OPENGL display-t: -> (vaszon, GLPresenter).

    Hibat szandekosan NEM nyel el. A kijelzo visszavetele versenyezhet egy
    masik processz DRM-master birtoklasaval, es ott az ujraprobalkozas a
    helyes valasz, nem a visszaeses a sima set_mode()-ra: az ezen a gepen
    fekete kepet adna. A hivo dontse el, melyiket akarja.

    A set_mode() altal adott felszinre OPENGL modban nem szabad rajzolni,
    ezert a rajzolas sajat, offscreen vaszonra megy.
    """
    pygame.display.set_mode(
        native_display_size(canvas_size),
        pygame.OPENGL | pygame.DOUBLEBUF | pygame.FULLSCREEN,
    )
    kikuldo = GLPresenter(canvas_size, smooth=smooth)
    return pygame.Surface(canvas_size), kikuldo


def open_display(canvas_size, smooth=True, caption=None, fallback_flags=0):
    """Vaszon + kikuldo fuggveny nyitasa, a gepnek megfelelo uton.

    A kabinet Pi 4-en a sima set_mode() texturazott utja nem jut ki a
    kepernyore (lasd a modul fejleceben), ezert ott OPENGL display nyilik
    es a vasznat a GLPresenter kuldi ki. Barhol masutt - fejlesztoi gepen,
    ablakos modban - a sima set_mode() marad.

    Ezt a kulon processzben futo kepernyoknek (firmware update, gitar-chart
    szerkeszto) is hasznalniuk KELL: sajat pygame-display-t nyitnak, tehat
    a GUI megoldasa nem ovja oket, es a Pi 4-en vakon futnanak.

    A fallback_flags csak a sima utra vonatkozik (pl. FULLSCREEN egy
    fejlesztoi gepen); a GLES2 uton a display mindig teljes kepernyos.

    Visszaad: (vaszon, kikuldo). A kikuldot kell hivni a sima
    pygame.display.flip() helyett.
    """
    try:
        pygame.display.init()
    except pygame.error:
        pass
    if caption:
        try:
            pygame.display.set_caption(caption)
        except pygame.error:
            pass

    if gl_path_needed():
        try:
            vaszon, kikuldo = open_gl_display(canvas_size, smooth=smooth)
            return vaszon, lambda: kikuldo.present(vaszon)
        except Exception as exc:  # pragma: no cover - csak a kabineten fut
            print("[gl_present] a GLES2 ut nem nyithato (%s), marad a sima "
                  "set_mode()" % exc)

    vaszon = pygame.display.set_mode(canvas_size, fallback_flags)
    return vaszon, pygame.display.flip
