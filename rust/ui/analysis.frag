#version 440
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(binding = 1) uniform sampler2D source;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float analysisMode;
    float low;
    float high;
    vec2 sampleStep;
} ub;
float luma(vec2 p) { return dot(texture(source,p).rgb,vec3(.2126,.7152,.0722)); }
void main() {
    vec2 p = qt_TexCoord0;
    float y = luma(p);
    vec3 rgb;
    if (ub.analysisMode < 1.5) {
        vec2 d = ub.sampleStep;
        float surround = .25 * (luma(p+d)+luma(p-d)+luma(p+vec2(d.x,-d.y))+luma(p+vec2(-d.x,d.y)));
        rgb = vec3(clamp(y+.4*(y-surround),0.,1.));
    } else {
        float t = clamp((255.*y-ub.low)/max(1.,ub.high-ub.low),0.,1.)*4.;
        vec3 palette[5] = vec3[5](vec3(35,12,72),vec3(45,80,145),vec3(28,145,135),vec3(145,204,82),vec3(255,241,95));
        int i = min(int(t),3);
        rgb = mix(palette[i],palette[i+1],t-float(i))/255.;
    }
    fragColor = vec4(rgb,1.)*ub.qt_Opacity;
}
