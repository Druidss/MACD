import { registerWidgetAction } from '@luxalgo/vela/plugin';
import type { VelaWorkspace } from '@luxalgo/vela/workspace';

export function pngBlob(dataUrl:string):Blob {
  const prefix='data:image/png;base64,';
  if(!dataUrl.startsWith(prefix))throw Error('Screenshot is not PNG');
  const binary=atob(dataUrl.slice(prefix.length));
  const bytes=new Uint8Array(binary.length);
  for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);
  return new Blob([bytes],{type:'image/png'});
}

export async function copyWorkspaceScreenshot(workspace:VelaWorkspace):Promise<void> {
  try {
    if(!navigator.clipboard?.write||typeof ClipboardItem==='undefined')throw Error('Clipboard image unsupported');
    const data=workspace.screenshot();
    if(!data)throw Error('No chart image');
    // The screenshot and Blob conversion are synchronous, so write is called while
    // the click still has browser user activation (including Safari on iPhone).
    await navigator.clipboard.write([new ClipboardItem({'image/png':pngBlob(data)})]);
    workspace.toast('截图已复制到剪贴板，可直接粘贴到 Figma','success');
  } catch {
    workspace.toast('无法访问图片剪贴板，请允许浏览器的剪贴板权限后重试','error');
  }
}
export function registerScreenshotClipboard(getWorkspace:()=>VelaWorkspace):void {
  registerWidgetAction({id:'screenshot',target:'topbar',label:'复制截图到剪贴板',icon:'camera',iconOnly:true,mobile:'menu',run:()=>void copyWorkspaceScreenshot(getWorkspace())});
}
