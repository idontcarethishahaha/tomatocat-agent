var WaterCaustics=(function(e){Object.defineProperty(e,Symbol.toStringTag,{value:`Module`});function t(e,t,n){return Math.min(Math.max(e,t),n)}function n(e,n,r){let i=t((r-e)/(n-e),0,1);return i*i*(3-2*i)}function r(e,t,n){let r=Math.cos(n),i=Math.sin(n);return[r*e-i*t,i*e+r*t]}function i(e,t,n){let r=Math.abs(Math.sin(e+n*.07)),i=Math.abs(Math.sin(e*-.5+t*.8660254-n*.05)),a=Math.abs(Math.sin(e*-.5+t*-.8660254+n*.04));return Math.min(r,i,a)}function a(e,t,n,a,o,s,c,l){let[u,d]=r(e,t,.22+a*.41+(o-.45)*.55),f=1.18+(.9-1.18)*o;u*=f,d/=f;let p=.38+(.58-.38)*o;u+=Math.sin(d*(1.05+a*.17)+u*.21+n*(.33+a*.05)+a*1.4)*p,d+=Math.cos(u*(.91+a*.14)-d*.27-n*(.28+a*.04)+a*.9)*p,u+=Math.sin(d*1.93+n*.19+a)*(p*.38),d+=Math.cos(u*1.71-n*.16+a*1.3)*(p*.38);let m=i(u,d,n),h=.5+.5*Math.sin(u*3.05+n*.14+a)*Math.sin(d*2.35-n*.11);h=h*.55+(.5+.5*Math.sin(u*5.2-d*3.1+n*.2))*.45;let g=1+(.42+1.48*h-1)*l,_=(14.2+(3.15-14.2)*c)/Math.max(g,.28),v=.1+.12*s;return .2/(m*_+v)}function o(e,i,o,s,c,l,u,d){let f=a(e,i,o,0,l,c,u,d),[p,m]=r(e*1.62+2.1,i*1.62-1.4,.72),h=a(p,m,o*.81,1,l,c,u,d),[g,_]=r(e*2.35-1.6,i*2.35+2,1.18),v=a(g,_,o*.64,2,l,c,u,d),y=.18+.54*n(.25,1.4,s),b=.04+(.4-.04)*n(.7,2.1,s),x=Math.max(f,h*y)+v*b*.45;return x=t(x,0,1.6)**(1.35+(1.05-1.35)*c),[n(.22,.95,x),n(.04,.62,x)]}function s(e,r,i,a,s,c,l,u,d,f,p,m,h,g,_){let v=Math.max(a,1),y=(18+10*n(.2,2.1,t(u,.15,2.4)))*c,[b,x]=o((e*2-i)/v*y,(r*2-a)/v*y,s*.32,t(u,.15,2.4),t(d,0,1),t(f,0,1),t(p,0,1),t(m,0,1)),S=x*l*1.12,C=b*.2,w=n(.02,1,t(S*.92+C*.4,0,1));return[g[0]+(h[0]-g[0])*w,g[1]+(h[1]-g[1])*w,g[2]+(h[2]-g[2])*w,Math.min(Math.max(_+S*.42+C*.08,0),.52)]}var c=150;function l(e){let t=e.getContext(`2d`,{alpha:!0});if(!t)return null;let n=document.createElement(`canvas`),r=n.getContext(`2d`,{willReadFrequently:!0});if(!r)return null;let i=new Uint8ClampedArray(4),a=null,o=-1e9;return{kind:`canvas2d`,resize:(t,n)=>{(e.width!==t||e.height!==n)&&(e.width=t,e.height=n)},frame:(l,u,d,f)=>{let p=Math.max(1,e.width),m=Math.max(1,e.height),h=Math.max(1,Math.min(c,p)),g=Math.max(1,Math.round(h*m/p));(n.width!==h||n.height!==g)&&(n.width=h,n.height=g,i=new Uint8ClampedArray(h*g*4),a=new ImageData(i,h,g),o=-1e9);let _=performance.now();if(!(o>=0&&_-o<50)){o=_,a||=new ImageData(i,h,g);for(let e=0;e<g;e++)for(let t=0;t<h;t++){let[n,r,a,o]=s(t+.5,g-e-.5,h,g,l,u.scale,u.intensity,u.density,u.blur,u.shape,u.strokeWidth,u.strokeVariance,d,f,u.tintStrength),c=(e*h+t)*4;i[c]=n*255,i[c+1]=r*255,i[c+2]=a*255,i[c+3]=o*255}r.putImageData(a,0,0),t.clearRect(0,0,p,m),t.imageSmoothingEnabled=!0,t.drawImage(n,0,0,p,m)}},dispose(){}}}function u(e){let t=u.canvas??=document.createElement(`canvas`);t.width=1,t.height=1;let n=t.getContext(`2d`,{willReadFrequently:!0});if(!n)return[1,1,1];n.clearRect(0,0,1,1),n.fillStyle=`#000`,n.fillStyle=e,n.fillRect(0,0,1,1);let r=n.getImageData(0,0,1,1).data;return[r[0]/255,r[1]/255,r[2]/255]}u.canvas=void 0;var d={intensity:1.2,speed:1.15,scale:.9,density:1,blur:.3,shape:.45,strokeWidth:.5,strokeVariance:.3,color:`#f4fff8`,tint:`#2f7d88`,tintStrength:.06,blendMode:`screen`,maxDpr:2},f=[{alpha:!0,premultipliedAlpha:!1,antialias:!1,depth:!1,stencil:!1,preserveDrawingBuffer:!1},{alpha:!0,premultipliedAlpha:!1},{alpha:!0},{}];function p(e){for(let t of f){let n=e.getContext(`webgl`,t)||e.getContext(`experimental-webgl`,t);if(n)return n}return null}function m(e,t,n){let r=e.createShader(t);if(!r)throw Error(`WebGL could not create a shader.`);if(e.shaderSource(r,n),e.compileShader(r),!e.getShaderParameter(r,e.COMPILE_STATUS)){let t=e.getShaderInfoLog(r)||`unknown compile error`;throw e.deleteShader(r),Error(t)}return r}function h(e,t,n){let r=m(e,e.VERTEX_SHADER,t),i=m(e,e.FRAGMENT_SHADER,n),a=e.createProgram();if(!a)throw Error(`WebGL could not create a program.`);if(e.attachShader(a,r),e.attachShader(a,i),e.linkProgram(a),e.deleteShader(r),e.deleteShader(i),!e.getProgramParameter(a,e.LINK_STATUS)){let t=e.getProgramInfoLog(a)||`unknown link error`;throw e.deleteProgram(a),Error(t)}return a}function g(e,t){let n=e.createBuffer();if(!n)throw Error(`WebGL could not create a buffer.`);e.bindBuffer(e.ARRAY_BUFFER,n),e.bufferData(e.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),e.STATIC_DRAW);let r=e.getAttribLocation(t,`a_pos`);return e.enableVertexAttribArray(r),e.vertexAttribPointer(r,2,e.FLOAT,!1,0,0),n}var _=`
attribute vec2 a_pos;
void main() {
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`,v=`
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif

uniform float u_time;
uniform vec2 u_resolution;
uniform float u_intensity;
uniform float u_scale;
uniform float u_density;
uniform float u_blur;
uniform float u_shape;
uniform float u_stroke_width;
uniform float u_stroke_variance;
uniform vec3 u_color;
uniform vec3 u_tint;
uniform float u_tint_strength;

vec2 rotate(vec2 p, float a) {
  float c = cos(a);
  float s = sin(a);
  return vec2(c * p.x - s * p.y, s * p.x + c * p.y);
}

float hexEdge(vec2 p, float t) {
  float a = abs(sin(dot(p, vec2(1.0, 0.0)) + t * 0.07));
  float b = abs(sin(dot(p, vec2(-0.5, 0.8660254)) - t * 0.05));
  float c = abs(sin(dot(p, vec2(-0.5, -0.8660254)) + t * 0.04));
  return min(a, min(b, c));
}

float plate(vec2 uv, float t, float fi, float shape, float blur, float width, float variance) {
  vec2 p = rotate(uv, 0.22 + fi * 0.41 + (shape - 0.45) * 0.55);
  float stretch = mix(1.18, 0.9, shape);
  p.x *= stretch;
  p.y /= stretch;

  float warp = mix(0.38, 0.58, shape);
  p += vec2(
    sin(p.y * (1.05 + fi * 0.17) + p.x * 0.21 + t * (0.33 + fi * 0.05) + fi * 1.4),
    cos(p.x * (0.91 + fi * 0.14) - p.y * 0.27 - t * (0.28 + fi * 0.04) + fi * 0.9)
  ) * warp;
  p += vec2(
    sin(p.y * 1.93 + t * 0.19 + fi),
    cos(p.x * 1.71 - t * 0.16 + fi * 1.3)
  ) * (warp * 0.38);

  float edge = hexEdge(p, t);
  float swell = 0.5 + 0.5 * sin(p.x * 3.05 + t * 0.14 + fi) * sin(p.y * 2.35 - t * 0.11);
  swell = mix(swell, 0.5 + 0.5 * sin(p.x * 5.2 - p.y * 3.1 + t * 0.2), 0.45);
  float widthMul = mix(1.0, mix(0.42, 1.9, swell), variance);
  float sharp = mix(14.2, 3.15, width) / max(widthMul, 0.28);
  float floorv = mix(0.1, 0.22, blur);
  return 0.2 / (edge * sharp + floorv);
}

vec2 causticLayers(vec2 uv, float t) {
  float shape = clamp(u_shape, 0.0, 1.0);
  float blur = clamp(u_blur, 0.0, 1.0);
  float density = clamp(u_density, 0.15, 2.4);
  float width = clamp(u_stroke_width, 0.0, 1.0);
  float variance = clamp(u_stroke_variance, 0.0, 1.0);

  float a = plate(uv, t, 0.0, shape, blur, width, variance);
  float b = plate(
    rotate(uv * 1.62 + vec2(2.1, -1.4), 0.72),
    t * 0.81,
    1.0,
    shape,
    blur,
    width,
    variance
  );
  float c = plate(
    rotate(uv * 2.35 + vec2(-1.6, 2.0), 1.18),
    t * 0.64,
    2.0,
    shape,
    blur,
    width,
    variance
  );

  float w2 = mix(0.18, 0.72, smoothstep(0.25, 1.4, density));
  float w3 = mix(0.04, 0.4, smoothstep(0.7, 2.1, density));
  float field = max(a, b * w2) + c * w3 * 0.45;
  field = pow(clamp(field, 0.0, 1.6), mix(1.35, 1.05, blur));

  float core = smoothstep(0.22, 0.95, field);
  float halo = smoothstep(0.04, 0.62, field);
  return vec2(core, halo);
}

void main() {
  vec2 frag = gl_FragCoord.xy;
  vec2 res = u_resolution;
  vec2 uv = (frag * 2.0 - res) / max(res.y, 1.0);
  float density = clamp(u_density, 0.15, 2.4);
  uv *= mix(18.0, 28.0, smoothstep(0.2, 2.1, density)) * u_scale;

  vec2 layers = causticLayers(uv, u_time * 0.32);
  float washLit = layers.y * u_intensity * 1.12;
  float spineSoft = layers.x * 0.2;
  float glow = clamp(washLit * 0.92 + spineSoft * 0.4, 0.0, 1.0);
  float highlight = smoothstep(0.02, 1.0, glow);
  vec3 rgb = mix(u_tint, u_color, highlight);
  float alpha = clamp(
    u_tint_strength + washLit * 0.42 + spineSoft * 0.08,
    0.0,
    0.52
  );

  gl_FragColor = vec4(rgb, alpha);
}
`;function y(e){let t=p(e);if(!t)return null;let n,r;try{n=h(t,_,v),t.useProgram(n),r=g(t,n)}catch{return null}let i=t.getUniformLocation(n,`u_time`),a=t.getUniformLocation(n,`u_resolution`),o=t.getUniformLocation(n,`u_intensity`),s=t.getUniformLocation(n,`u_scale`),c=t.getUniformLocation(n,`u_density`),l=t.getUniformLocation(n,`u_blur`),u=t.getUniformLocation(n,`u_shape`),d=t.getUniformLocation(n,`u_stroke_width`),f=t.getUniformLocation(n,`u_stroke_variance`),m=t.getUniformLocation(n,`u_color`),y=t.getUniformLocation(n,`u_tint`),b=t.getUniformLocation(n,`u_tint_strength`);return t.disable(t.DEPTH_TEST),t.disable(t.BLEND),t.clearColor(0,0,0,0),{kind:`webgl`,resize(n,r){(e.width!==n||e.height!==r)&&(e.width=n,e.height=r),t.viewport(0,0,e.width,e.height)},frame(p,h,g,_){t.useProgram(n),t.bindBuffer(t.ARRAY_BUFFER,r);let v=t.getAttribLocation(n,`a_pos`);t.enableVertexAttribArray(v),t.vertexAttribPointer(v,2,t.FLOAT,!1,0,0),t.uniform1f(i,p),t.uniform2f(a,e.width,e.height),t.uniform1f(o,h.intensity),t.uniform1f(s,h.scale),t.uniform1f(c,h.density),t.uniform1f(l,h.blur),t.uniform1f(u,h.shape),t.uniform1f(d,h.strokeWidth),t.uniform1f(f,h.strokeVariance),t.uniform3f(m,g[0],g[1],g[2]),t.uniform3f(y,_[0],_[1],_[2]),t.uniform1f(b,h.tintStrength),t.viewport(0,0,e.width,e.height),t.clear(t.COLOR_BUFFER_BIT),t.drawArrays(t.TRIANGLES,0,3)},dispose(){t.bindBuffer(t.ARRAY_BUFFER,null),t.deleteBuffer(r),t.deleteProgram(n)}}}function b(){return typeof navigator>`u`?!1:/AppleWebKit\//.test(navigator.userAgent)&&!/(Android|Chrome|Chromium|Edg|OPR)\//.test(navigator.userAgent)}function x(e,t){return t?{...e,blendMode:`normal`,maxDpr:Math.min(e.maxDpr,1)}:e}function S(e={},t=!1){let n=typeof matchMedia==`function`&&matchMedia(`(prefers-reduced-motion: reduce)`).matches;return x({intensity:e.intensity??d.intensity,speed:e.speed??(n?0:d.speed),scale:e.scale??d.scale,density:e.density??d.density,blur:e.blur??d.blur,shape:e.shape??d.shape,strokeWidth:e.strokeWidth??d.strokeWidth,strokeVariance:e.strokeVariance??d.strokeVariance,color:e.color??d.color,tint:e.tint??d.tint,tintStrength:e.tintStrength??d.tintStrength,blendMode:e.blendMode??d.blendMode,maxDpr:e.maxDpr??d.maxDpr},t)}function C(e,t){if(t)return`none`;let n=Math.max(0,e-.18)*3.6;return n>.08?`blur(${n.toFixed(2)}px)`:`none`}function w(e,t,n,r){e.setAttribute(`aria-hidden`,`true`),Object.assign(e.style,{position:`absolute`,inset:`0`,width:`100%`,height:`100%`,display:`block`,pointerEvents:`none`,mixBlendMode:t,filter:C(n,r)})}function T(e,t,n){let r=document.createElement(`canvas`);return w(r,e,t,n),r}function E(e,t={}){if(!e)throw Error(`mountWaterCaustics requires a target element.`);let n=b(),r=S(t,n),i=e.style.position,a=!1;getComputedStyle(e).position===`static`&&(e.style.position=`relative`,a=!0);let o=T(r.blendMode,r.blur,n),s=y(o),c=o;if(!s){let e=T(r.blendMode,r.blur,n);s=l(e),c=e}if(!s)return c.dataset.waterCaustics=`unsupported`,c.dataset.waterCausticsError=`No canvas renderer available.`,console.warn(`water-caustics: No canvas renderer available.`),e.appendChild(c),{canvas:c,get paused(){return!0},pause(){},resume(){},setOptions(){},resize(){},destroy(){c.remove(),a&&(e.style.position=i)}};c.dataset.waterCaustics=s.kind,e.appendChild(c);let d=u(r.color),f=u(r.tint),p=0,m=0,h=performance.now(),g=r.speed===0,_=!1,v=()=>{let t=Math.min(window.devicePixelRatio||1,r.maxDpr),n=Math.max(1,e.clientWidth),i=Math.max(1,e.clientHeight);s.resize(Math.max(1,Math.round(n*t)),Math.max(1,Math.round(i*t)))},w=e=>{_||(g||(m+=(e-h)*.001*r.speed),h=e,v(),s.frame(m,r,d,f))},E=e=>{w(e),!g&&!_&&(p=requestAnimationFrame(E))},D=()=>{_||g||(cancelAnimationFrame(p),h=performance.now(),p=requestAnimationFrame(E))};v(),w(h),g||(p=requestAnimationFrame(E));let O=new ResizeObserver(()=>{g&&w(performance.now())});O.observe(e);let k=e=>{e.preventDefault(),cancelAnimationFrame(p)},A=()=>{_||D()};c.addEventListener(`webglcontextlost`,k),c.addEventListener(`webglcontextrestored`,A);let j={canvas:c,get paused(){return g},pause(){_||g||(g=!0,cancelAnimationFrame(p))},resume(){!_&&g&&(g=!1,D())},setOptions(e){if(_)return;let t=e.speed!==void 0;r=x({...r,...e},n),e.color&&(d=u(r.color)),e.tint&&(f=u(r.tint)),e.blendMode&&(c.style.mixBlendMode=r.blendMode),e.blur!==void 0&&(c.style.filter=C(r.blur,n)),e.maxDpr!==void 0&&v(),r.speed===0?(j.pause(),w(performance.now())):t&&g?j.resume():g&&w(performance.now())},resize(){_||w(performance.now())},destroy(){_||(_=!0,cancelAnimationFrame(p),O.disconnect(),c.removeEventListener(`webglcontextlost`,k),c.removeEventListener(`webglcontextrestored`,A),s.dispose(),c.remove(),a&&(e.style.position=i))}};return j}return e.DEFAULTS=d,e.mountWaterCaustics=E,e})({});
//# sourceMappingURL=water-caustics.iife.js.map