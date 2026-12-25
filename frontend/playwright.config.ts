import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir:"./tests",
  timeout:45000,
  workers:1,
  use:{
    baseURL:process.env.QA_E2E_BASE_URL||"http://127.0.0.1:8765",
    headless:true,
    viewport:{width:1360,height:900},
    launchOptions:process.env.QA_E2E_CHROMIUM?{executablePath:process.env.QA_E2E_CHROMIUM}:undefined,
    screenshot:"only-on-failure",
    trace:"retain-on-failure"
  }
});
