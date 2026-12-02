const {defineConfig}=require('@playwright/test');
module.exports=defineConfig({testDir:'./tests/browser',workers:1,use:{baseURL:'http://127.0.0.1:8175',headless:true},webServer:{command:'.venv/bin/python tests/e2e_server.py',url:'http://127.0.0.1:8175/login',reuseExistingServer:false,timeout:15000}});
