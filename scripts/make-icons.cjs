const fs=require('node:fs'),path=require('node:path'),{spawnSync}=require('node:child_process');
const {Resvg}=require('@resvg/resvg-js');
const root=path.resolve(__dirname,'..'),assets=path.join(root,'assets');
const svg=fs.readFileSync(path.join(assets,'icon.svg'));
function png(source,width){return new Resvg(source,{fitTo:{mode:'width',value:width}}).render().asPng();}
fs.writeFileSync(path.join(assets,'icon.png'),png(svg,1024));
fs.writeFileSync(path.join(assets,'trayTemplate.png'),png(fs.readFileSync(path.join(assets,'tray.svg')),40));
if(process.platform==='darwin'){
 const folder=path.join(root,'build/work/icon.iconset');fs.mkdirSync(folder,{recursive:true});
 for(const size of [16,32,128,256,512])for(const scale of [1,2])fs.writeFileSync(path.join(folder,`icon_${size}x${size}${scale===2?'@2x':''}.png`),png(svg,size*scale));
 const result=spawnSync('iconutil',['-c','icns',folder,'-o',path.join(assets,'icon.icns')],{stdio:'inherit'});if(result.status)process.exit(result.status);
}
