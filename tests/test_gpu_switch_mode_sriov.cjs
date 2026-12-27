// Switch Mode text of an SR-IOV GPU: ProxMenux-managed Intel iGPU or external.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const app=path.resolve(__dirname,'../AppImage'),ts=require(path.join(app,'node_modules/typescript'))
const react=require(path.join(app,'node_modules/react'))
const {renderToStaticMarkup}=require(path.join(app,'node_modules/react-dom/server'))
const options={compilerOptions:{target:ts.ScriptTarget.ES2020,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true}}
const indicator=ts.transpileModule(fs.readFileSync(path.join(app,'components/gpu-switch-mode-indicator.tsx'),'utf8'),options).outputText
const locales=fs.readdirSync(path.join(app,'messages')).filter(name=>fs.existsSync(path.join(app,'messages',name,'common.json')))
assert.equal(locales.length,9)
for(const locale of locales){
 const catalog=JSON.parse(fs.readFileSync(path.join(app,'messages',locale,'common.json'),'utf8'))
 const t=(key,params={})=>{const text=key.split('.').reduce((x,k)=>x?.[k],catalog);assert.equal(typeof text,'string',locale+' '+key);return text.replace(/\{(\w+)\}/g,(_,k)=>String(params[k]??''))}
 const exports={}
 vm.runInNewContext(indicator,{exports,require:name=>{
  if(name==='react')return react
  if(name==='react/jsx-runtime')return require(path.join(app,'node_modules/react/jsx-runtime'))
  if(name==='@/lib/utils')return {cn:(...parts)=>parts.filter(Boolean).join(' ')}
  if(name==='../lib/i18n/provider')return {useT:()=>t}
  throw Error('Unexpected boundary '+name)
 }})
 const render=props=>renderToStaticMarkup(react.createElement(exports.GpuSwitchModeIndicator,{mode:'sriov',...props}))
 const words=catalog.hardware.gpuSwitch
 assert.ok(words.virtualFunctionsProxMenux.includes('ProxMenux')&&words.virtualFunctionsProxMenux.includes('Intel iGPU SR-IOV'),locale)
 const pf=render({sriovManaged:true,sriovInfo:{role:'pf-active',vfCount:2,totalvfs:7}})
 assert.ok(pf.includes(words.virtualFunctionsProxMenux)&&!pf.includes(words.virtualFunctionsExternal),locale+' managed PF')
 const pending=render({sriovManaged:true})
 assert.ok(pending.includes(words.virtualFunctionsProxMenux),locale+' managed PF before the reboot')
 const vf=render({sriovManaged:true,sriovInfo:{role:'vf',physfn:'0000:00:02.0'}})
 assert.ok(vf.includes(words.virtualFunctionsProxMenux),locale+' VF of the managed PF')
 const external=render({sriovInfo:{role:'pf-active',vfCount:4}})
 assert.ok(external.includes(words.virtualFunctionsExternal)&&!external.includes(words.virtualFunctionsProxMenux),locale+' external')
 assert.ok(!render({mode:'lxc',sriovManaged:true}).includes(words.virtualFunctionsProxMenux),locale+' not in SR-IOV mode')
}

// The card marks the managed PF and the VFs whose parent is that PF.
const source=fs.readFileSync(path.join(app,'components/hardware.tsx'),'utf8')
const helper=source.match(/^const isProxMenuxSriov = [\s\S]*?^}\n/m)
assert.ok(helper,'isProxMenuxSriov in hardware.tsx')
assert.ok(source.includes('sriovManaged={isProxMenuxSriov(gpu, '))
const context={}
vm.runInNewContext(ts.transpileModule(helper[0]+'this.isProxMenuxSriov = isProxMenuxSriov\n',options).outputText,context)
const managedPf={slot:'00:02.0',sriov_role:'pf-active',sriov_intel:{managed:true}}
const vf={slot:'0000:00:02.1',sriov_role:'vf',sriov_physfn:'0000:00:02.0'}
const otherVf={slot:'0000:03:00.1',sriov_role:'vf',sriov_physfn:'0000:03:00.0'}
const gpus=[managedPf,vf,otherVf,{slot:'0000:03:00.0',sriov_role:'pf-active'}]
assert.equal(context.isProxMenuxSriov(managedPf,gpus),true)
assert.equal(context.isProxMenuxSriov(vf,gpus),true)
assert.equal(context.isProxMenuxSriov(otherVf,gpus),false)
assert.equal(context.isProxMenuxSriov(vf,[{...managedPf,sriov_intel:{managed:false}},vf]),false)
assert.equal(context.isProxMenuxSriov({slot:'0000:03:00.0',sriov_role:'pf-active'},gpus),false)
console.log('PASS SR-IOV Switch Mode text: ProxMenux-managed Intel PF and VFs vs external, 9 locales')
