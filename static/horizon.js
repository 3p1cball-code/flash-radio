// Ein eigenes Plattencover pro Titel: Sonne und gestaffelte Frequenzlinien.
const canvas = document.getElementById("horizon");
let coverKey;
function drawHorizon(key) {
  const w = canvas.clientWidth * 2, h = canvas.clientHeight * 2;
  if (coverKey === key && canvas.width === w && canvas.height === h) return;
  coverKey = key;
  canvas.width = w; canvas.height = h;
  const ctx = canvas.getContext("2d");
  let seed = 0;
  for (const ch of key) seed = (seed * 31 + ch.charCodeAt(0)) >>> 0;
  const rand = () => (seed = (1664525 * seed + 1013904223) >>> 0) / 4294967296;
  const hue = key === "Melodic House" ? 14 : [12, 326, 202, 263, 172, 20][Math.floor(rand()*6)];
  const sky = ctx.createLinearGradient(0,0,0,h*.88);
  sky.addColorStop(0,`hsl(${hue-24} 67% 31%)`);
  sky.addColorStop(.59,`hsl(${hue} 98% 62%)`);
  sky.addColorStop(1,"#ffcc7c");
  ctx.fillStyle=sky;ctx.fillRect(0,0,w,h);
  const x = w*.74, y = h*.43, r = Math.min(h*.32,w*.207);
  const sun = ctx.createLinearGradient(0,y-r,0,y+r);
  sun.addColorStop(0,"#fff4b6");sun.addColorStop(1,"#ff9b59");
  ctx.fillStyle=sun;ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);ctx.fill();
  const phase=rand()*6;
  for(let i=0;i<50;i++){
    ctx.beginPath();ctx.moveTo(0,h);
    for(let j=0;j<=w;j+=2){
      const u=j/w, z=i/50;
      const v=.51+z*.66+.085*Math.sin(9*u+z*4+phase)+.055*Math.cos(17*u-z*6)
        +.028*Math.sin(31*u+z*4+phase)+.025*Math.cos(u*6+phase)*Math.sin(61*u-z*9);
      ctx.lineTo(j,h*v);
    }
    ctx.lineTo(w,h);ctx.fillStyle=`hsl(${hue-30} 44% ${28-i*.46}%)`;ctx.fill();
    ctx.lineWidth=1.6;ctx.strokeStyle=`hsla(${hue+10},100%,77%,.55)`;ctx.stroke();
  }
  const img=ctx.getImageData(0,0,w,h);
  for(let i=0;i<img.data.length;i+=4){
    const n=(rand()-.5)*23;
    for(let a=0;a<3;a++)img.data[i+a]+=n;
  }
  ctx.putImageData(img,0,0);
}
new ResizeObserver(()=>{if(coverKey) drawHorizon(coverKey)}).observe(canvas);
