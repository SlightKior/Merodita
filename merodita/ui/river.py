"""Offscreen rendering for 凭栏静听滔滔水, using the supplied scene textures."""
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext, QVector2D, QVector4D
from PySide6.QtOpenGL import (
    QOpenGLFramebufferObject, QOpenGLShader, QOpenGLShaderProgram,
    QOpenGLTexture, QOpenGLVertexArrayObject,
)

from ..paths import package_asset

VERTEX = """#version 330
out vec2 uv;
uniform vec4 crop;
void main() {
    vec2 a = vec2(gl_VertexID == 1 ? 3. : -1., gl_VertexID == 2 ? 3. : -1.);
    uv = (a * vec2(.5, -.5) + .5) * crop.xy + crop.zw;
    gl_Position = vec4(a, 0., 1.);
}
"""


class RiverScene:
    def __init__(self):
        self.context = QOpenGLContext()
        self.surface = QOffscreenSurface()
        self.textures = []
        self.target = self.program = self.vao = None
        if not self.context.create():
            raise RuntimeError("OpenGL initialization failed")
        self.surface.setFormat(self.context.format())
        self.surface.create()
        if not self.context.makeCurrent(self.surface):
            raise RuntimeError("Offscreen surface unavailable")
        try:
            self.prepare()
        except Exception:
            self.close()
            raise
        finally:
            self.context.doneCurrent()

    def prepare(self):
        assets = package_asset("river")
        self.program = QOpenGLShaderProgram()
        fragment = (assets / "river.frag").read_text(encoding="utf8")
        if not (self.program.addShaderFromSourceCode(QOpenGLShader.Vertex, VERTEX)
                and self.program.addShaderFromSourceCode(QOpenGLShader.Fragment, fragment)
                and self.program.link() and self.program.bind()):
            raise RuntimeError(self.program.log())
        self.vao = QOpenGLVertexArrayObject()
        if not self.vao.create():
            raise RuntimeError("OpenGL vertex array unavailable")
        self.vao.bind()
        for unit, name in enumerate(("photo", "windMap", "weather", "clouds", "ships")):
            image = QImage(str(assets / f"{name}.png"))
            if image.isNull():
                raise RuntimeError(name)
            texture = QOpenGLTexture(image, QOpenGLTexture.DontGenerateMipMaps)
            texture.setWrapMode(QOpenGLTexture.ClampToEdge)
            texture.setMinMagFilters(QOpenGLTexture.Linear, QOpenGLTexture.Linear)
            self.textures.append(texture)
            self.program.setUniformValue1i(self.program.uniformLocation(name), unit)
        self.program.setUniformValue("power", QVector2D(1, 1))

    def render(self, size, seconds):
        if not self.context.makeCurrent(self.surface):
            raise RuntimeError("OpenGL context lost")
        try:
            if self.target is None or self.target.size() != size:
                self.target = QOpenGLFramebufferObject(size)
            if not self.target.bind():
                raise RuntimeError("Framebuffer unavailable")
            gl = self.context.functions()
            gl.glViewport(0, 0, size.width(), size.height())
            for unit, texture in enumerate(self.textures):
                texture.bind(unit)
            aspect = size.width() / size.height() * 936 / 1681
            dx, dy = min(1, aspect), min(1, 1 / aspect)
            self.program.setUniformValue("crop", QVector4D(dx, dy, (1-dx)*.68, (1-dy)*.45))
            self.program.setUniformValue("clock", QVector4D(seconds, seconds*3.9, seconds, seconds % 1600))
            gl.glDrawArrays(0x0004, 0, 3)  # GL_TRIANGLES
            return self.target.toImage()
        finally:
            self.context.doneCurrent()

    def close(self):
        if self.context.makeCurrent(self.surface):
            self.textures.clear()
            self.target = self.vao = self.program = None
            self.context.doneCurrent()
        self.surface.destroy()
