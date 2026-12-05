import {useLayoutEffect,useRef,type ReactNode} from 'react';

export function ChatExecutionStep({children,onExpanded}:{children:ReactNode;onExpanded?:()=>void}){
  const element=useRef<HTMLDivElement>(null);

  useLayoutEffect(()=>{
    const row=element.current;
    // Rows already mounted inside a closed disclosure should appear immediately when it opens.
    if(!row?.closest('.chat-execution[open]')||row.closest('[hidden]')||!row.animate)return;

    row.dataset.expanding='';
    const animation=row.animate([
      {gridTemplateRows:'0fr',opacity:.2},
      {gridTemplateRows:'1fr',opacity:1},
    ],{duration:360,easing:'cubic-bezier(.18,.78,.24,1)'});
    animation.onfinish=()=>{
      delete row.dataset.expanding;
      onExpanded?.();
    };
    return()=>{
      animation.onfinish=null;
      animation.cancel();
      delete row.dataset.expanding;
    };
  },[onExpanded]);

  return <div ref={element} className="chat-execution-step"><div>{children}</div></div>;
}
