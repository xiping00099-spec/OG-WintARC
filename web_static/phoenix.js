/* phoenix.js - plays the Phoenix with real transparency. phoenix.mp4 holds colour (top half) and alpha (bottom half); one WebGL
   pass joins them and every .phx on the page copies the result. Without WebGL, autoplay or motion, the still image stays. */
(function () {
  'use strict';
  var d = document.documentElement, me = document.currentScript;
  if (d.getAttribute('data-motion') === 'reduce' || matchMedia('(prefers-reduced-motion: reduce)').matches || !document.querySelector('.phx')) return;
  var gc = document.createElement('canvas'), gl = gc.getContext('webgl');
  if (!gl) return;
  gc.width = 948; gc.height = 970; gl.viewport(0, 0, 948, 970);
  function sh(type, src) { var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(pg, s); }
  var pg = gl.createProgram();
  sh(gl.VERTEX_SHADER, 'attribute vec2 p;varying vec2 t;void main(){t=vec2(p.x*.5+.5,.5-p.y*.5);gl_Position=vec4(p,0.,1.);}');
  sh(gl.FRAGMENT_SHADER, 'precision mediump float;varying vec2 t;uniform sampler2D s;void main(){vec3 c=texture2D(s,vec2(t.x,t.y*.5)).rgb;float a=texture2D(s,vec2(t.x,t.y*.5+.5)).g;gl_FragColor=vec4(min(c,vec3(a)),a);}');
  gl.linkProgram(pg); gl.useProgram(pg);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  var loc = gl.getAttribLocation(pg, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
  [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T].forEach(function (k) { gl.texParameteri(gl.TEXTURE_2D, k, gl.CLAMP_TO_EDGE); });
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  var v = document.createElement('video');
  v.muted = v.loop = v.playsInline = true; v.preload = 'auto';
  v.src = me.src.replace('phoenix.js', 'phoenix.mp4');
  var seen = -1;
  function frame() {
    requestAnimationFrame(frame);
    if (v.readyState < 2 || v.currentTime === seen) return;
    seen = v.currentTime;
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, v);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    var all = document.querySelectorAll('.phx'), dpr = Math.min(window.devicePixelRatio || 1, 2);
    for (var i = 0; i < all.length; i++) {
      var el = all[i], c = el.querySelector('canvas') || el.appendChild(document.createElement('canvas')), r = el.getBoundingClientRect();
      if (!r.width || r.bottom < 0 || r.top > innerHeight) continue;
      var w = Math.min(948, Math.round(el.offsetWidth * dpr)), h = Math.round(w * 970 / 948);
      if (c.width !== w) { c.width = w; c.height = h; }
      var x = c.getContext('2d'); x.imageSmoothingQuality = 'high'; x.clearRect(0, 0, w, h); x.drawImage(gc, 0, 0, w, h);
      el.classList.add('on');
    }
  }
  function play() { var p = v.play(); if (p) p.catch(function () {}); }
  document.addEventListener('click', function (e) { if (e.target.closest('[data-cr-enter]')) v.currentTime = 0; play(); });
  play(); frame();
})();
