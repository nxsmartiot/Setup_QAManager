import {defineConfig} from "vite";
export default defineConfig({server:{host:"127.0.0.1",proxy:{"/api":{target:"http://127.0.0.1:8765",ws:true},"/ws":{target:"ws://127.0.0.1:8765",ws:true}}},build:{outDir:"dist",emptyOutDir:true}});
