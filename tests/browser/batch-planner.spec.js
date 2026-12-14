const {test,expect}=require('@playwright/test');
async function login(page){await page.goto('/login');await page.fill('#username','beheer');await page.fill('#password','BrowserAdmin1234');await Promise.all([page.waitForURL('/'),page.click('button[type="submit"]')])}

test('nieuwe planning aanmaken vanuit geplakte kolom',async({page})=>{
  await login(page);await page.click('text=Batch planner');
  await expect(page.locator('#plans')).toContainText('Browserplanning');
  await page.fill('#planName','Nieuwe test');
  await page.fill('#pasteHost textarea','111\n222\n222\n333');
  await expect(page.locator('.planner-paste-preview')).toContainText('4 regels');
  await page.click('#createPlan');
  await page.waitForURL(/\/batch\/planner\/[0-9a-f-]+$/);
  await expect(page.locator('#queryStatus')).toContainText('Onderzoeken ophalen… 0 van 3');
});

test('filteren, per pagina selecteren, pseudonimiseren en naar batch',async({page})=>{
  await login(page);await page.goto('/batch/planner/browser-plan');
  await expect(page.locator('#queryStatus')).toContainText('30 patiënten opgehaald');
  await page.selectOption('#perPage','10');
  await page.click('#addGroup');
  await page.locator('#groups [data-k="value"]').first().fill('punctie, biopt');
  await expect(page.locator('#counters')).toContainText('15 van 60 onderzoeken');
  await page.check('#onlyMatches');await page.check('#onlyMatchStudies');
  await expect(page.locator('.planner-patient')).toHaveCount(10);
  await expect(page.locator('#pagerTop')).toContainText('Pagina 1 van 2');
  await page.click('#selectPageMatches');
  await expect(page.locator('#counters')).toContainText('10 geselecteerd bij 10 patiënten');
  await expect(page.locator('#counters')).toContainText('1 van 2 pagina\'s nagelopen');
  await page.reload();
  await expect(page.locator('#counters')).toContainText('10 geselecteerd');
  await expect(page.locator('#onlyMatches')).toBeChecked();
  await expect(page.locator('#groups [data-k="value"]').first()).toHaveValue('punctie, biopt');
  await page.locator('#pagerTop [data-page="2"]').click();
  await expect(page.locator('#pagerTop')).toContainText('Pagina 2 van 2');
  await expect(page.locator('.planner-patient input[type=checkbox]:checked')).toHaveCount(0);
  await page.click('#toBatch');
  await expect(page.locator('#pseudoView')).toBeVisible();
  await expect(page.locator('#pseudoProblems')).toContainText('gewenst patiëntnummer ontbreekt');
  const pasted=Array.from({length:10},(_,i)=>`PAT${String(i*2+1).padStart(2,'0')}\tSTUDIE-${i+1}`).join('\n');
  await page.fill('#pseudoPasteHost textarea',pasted);
  await page.click('#applyPseudoPaste');
  await expect(page.locator('#pseudoProblems')).toBeHidden();
  await expect(page.locator('#pseudoRows input[data-k="desired_patient_id"]').first()).toHaveValue('STUDIE-1');
  await page.click('#toBatch');
  await page.waitForURL(/\/batch\?planner=browser-plan/);
  await expect(page.locator('#importSuccess')).toContainText('10 onderzoeken van 10 patiënt(en)');
  await expect(page.locator('#projectName')).toHaveValue('Browserplanning');
  await expect(page.locator('#rows tr')).toHaveCount(10);
  await expect(page.locator('#rows tr').first()).toContainText('STUDIE-1');
  await expect(page.locator('#pasteArea')).toBeHidden();
});

test('selectie downloaden als Excel met gekozen kolommen',async({page})=>{
  await login(page);await page.goto('/batch/planner/browser-plan');
  await expect(page.locator('#queryStatus')).toContainText('30 patiënten opgehaald');
  await page.click('#clearFilter');
  await page.click('#selectPageMatches');
  await expect(page.locator('.planner-patient input[type=checkbox]:checked').first()).toBeVisible();
  await page.click('#openExport');
  await expect(page.locator('#exportDialog')).toBeVisible();
  await expect(page.locator('#exportDialog')).toContainText('Identificeerbaar');
  await page.locator('#exportColumns input[value="accession"]').uncheck();
  const [download]=await Promise.all([page.waitForEvent('download'),page.click('#exportDownload')]);
  expect(download.suggestedFilename()).toMatch(/^Browserplanning-selectie-\d{8}\.xlsx$/);
  const fs=require('fs'),path=await download.path(),bytes=fs.readFileSync(path);
  expect(bytes.subarray(0,2).toString()).toBe('PK');
  await expect(page.locator('#exportDialog')).toBeHidden();
  await page.click('#openExport');
  await expect(page.locator('#exportColumns input[value="accession"]')).not.toBeChecked();
  await expect(page.locator('#exportColumns input[value="patient_id"]')).toBeChecked();
});
