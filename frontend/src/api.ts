export type Any = Record<string, any>;
export const authToken = () => sessionStorage.getItem("nexa_qa_token") || "";
export const saveToken = (token:string) => sessionStorage.setItem("nexa_qa_token", token);
export const clearToken = () => sessionStorage.removeItem("nexa_qa_token");
export async function api<T=Any>(path:string, options:RequestInit={}, token=authToken()):Promise<T> {
 const headers=new Headers(options.headers);
 if(token) headers.set("Authorization","Bearer "+token);
 if(options.body) headers.set("Content-Type","application/json");
 const response=await fetch("/api"+path,{...options,headers});
 if(response.status===401 && token) {
   clearToken();
   window.dispatchEvent(new Event("nexa:auth-required"));
 }
 if(!response.ok){
   let message:string=response.statusText || "Request failed";
   try{const payload=await response.json();message=typeof payload.detail==="string"?payload.detail:payload.detail?.map?.((d:Any)=>d.msg).join("; ")||payload.message||message;}catch{}
   throw new Error(message);
 }
 if(response.status===204) return {} as T;
 return response.json() as Promise<T>;
}
export const post=(url:string,body:unknown)=>api(url,{method:"POST",body:JSON.stringify(body)});
export const put=(url:string,body:unknown)=>api(url,{method:"PUT",body:JSON.stringify(body)});
export const asArray=(value:any,key?:string):Any[]=>{
 const source=key && value && !Array.isArray(value)?value[key]:value;
 if(Array.isArray(source))return source;
 if(source&&typeof source==="object")return Object.entries(source).map(([id,v])=>typeof v==="object"&&v!==null?{id,...v}:{id,name:String(v)});
 return [];
}
export async function exportReport(id:string,kind:string){
 const response=await fetch("/api/sessions/"+encodeURIComponent(id)+"/reports/"+kind,{headers:{Authorization:"Bearer "+authToken()}});
 if(!response.ok){let detail="Report not available";try{detail=(await response.json()).detail||detail}catch{}throw new Error(typeof detail==="string"?detail:"Report not available");}
 const blob=await response.blob(), url=URL.createObjectURL(blob);
 const anchor=document.createElement("a");
 const disposition=response.headers.get("content-disposition")||"";
 anchor.href=url;anchor.download=disposition.match(/filename="?([^";]+)"?/i)?.[1]||("Nexa-QA-"+id+"-"+kind+"."+({excel:"xlsx",json:"json"}[kind]||"pdf"));
 anchor.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
}
