#version 330
out vec4 color;
in vec2 uv;
uniform sampler2D photo,windMap,weather,clouds,ships;
uniform vec4 clock;
uniform vec2 power;
const vec2 size=vec2(1681.,936.);
float ship(vec2 p,float cx,float cy,float layer){
 vec2 d=p-vec2(cx,cy);
 if(abs(d.x)>90.||abs(d.y)>31.)return 0.;
 return texture(ships,(d+vec2(128.,32.+64.*layer))/vec2(256.,128.)).r*(1.-smoothstep(475.,590.,p.x))/3.;
}
void main(){
 vec2 p=uv*size;float x=p.x,y=p.y,t=clock.x;
 vec3 w=texture(windMap,uv).rgb;vec2 m=texture(weather,uv).rg;
 float gust=.86+.22*sin(t*.53)+.14*sin(t*.89+1.);
 float phase=1.34*t-y*.009+x*.004;
 float sway=sin(phase)+.39*sin(phase*1.57+x*.017)+.18*sin(2.9*t-y*.026-x*.018);
 vec2 h=vec2(4.7*sway,1.8*sin(phase+.65)+1.2*cos(2.1*t+x*.021-y*.009));
 vec2 f=vec2(1.75*sin(phase+.4)+.63*cos(2.2*t+.028*y),1.55*sin(phase+x*.013)+.55*sin(t*2.25+y*.024));
 vec2 b=vec2(2.65*sin(t*1.39+.021*x)+.9*sin(t*2.37-.043*x+.023*y),.93*sin(t*1.73+x*.041));
 vec2 delta=power.x*gust*(w.r*h+w.g*f+w.b*b);
 float wave=0.;
 if(m.g>0.){
 float r=clock.z;
 float a=sin(.51*y+.024*x-r*1.65+1.6*sin(y*.13-x*.036+r*.67));
 float z=cos(.88*y-.038*x+r*1.7+sin(x*.064+y*.1-r));
 wave=m.g*power.y*(a+.56*z+.37*sin(1.65*y+x*.07-r*2.4));
 delta+=vec2(.58,1.24)*wave;
 }
 vec3 col=texture(photo,(p+delta)/size).rgb;
 if(m.r>0.){
 float u=(x+clock.y+7.*sin(y*.018+clock.y*.009))/905.;
 vec2 q=vec2(1.-abs(mod(u,2.)-1.),(y+4.*sin(.01*x+.013*clock.y))/455.);
 col+=.89*m.r*(texture(clouds,q).rgb-texture(clouds,p/vec2(905.,455.)).rgb);
 }
 if(x<600.&&y>645.&&y<805.){
 float l=mod(272.+clock.w*5.,800.)-100.,j=mod(513.-clock.w*6.5,800.)-100.;
 float s=ship(p,l,704.+(l-172.)*.092+.45*sin(clock.w*1.55),0.)+ship(p,j,753.+(j-413.)*.092+.53*sin(clock.w*1.2),1.);
 col-=s*(1.-w.b)*vec3(.96,1.,1.04);
 }
 color=vec4(col+wave*vec3(.009,.011,.013),1.);
}
