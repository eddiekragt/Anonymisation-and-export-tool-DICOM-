const {test,expect}=require('@playwright/test');
const DUTCH=/(?<![\w-])(de|het|een|wordt|worden|niet|onderzoeken|instellingen|opslaan|verwijderen|gebruiker|gebruikers|bewaring|wachtwoord|aanmelden|afmelden|zoeken|selecteer|nieuwe|alleen|voor|naar|met|bij|ingesteld|beheer|laden|geen|wachten|bezig)(?![\w-])/gi;
const ALLOWED=['beheer','Standaardprofiel','Nederlands','DICOM-EXPORT-BEHEER','Browserproject'];
async function login(page){await page.context().addCookies([{name:'lang',value:'en',url:'http://127.0.0.1:8175'}]);await page.goto('/login');await expect(page.locator('h1')).toHaveText('Sign in');await page.fill('#username','beheer');await page.fill('#password','BrowserAdmin1234');await Promise.all([page.waitForURL('/'),page.click('button[type="submit"]')])}
async function dutchWords(page){let text=await page.locator('body').innerText();for(const word of ALLOWED)text=text.split(word).join(' ');return [...new Set((text.match(DUTCH)||[]).map(w=>w.toLowerCase()))]}
const pages=['/','/batch','/batch/projects','/audit','/manage/exports','/help','/help/admin','/settings','/settings/ldap','/settings/dicom','/settings/batch','/settings/resources','/settings/viewer','/settings/branding','/settings/export-profiles','/settings/export-profiles/standaardprofiel'];

test('alle schermen zijn Engels na het laden van de gegevens',async({page})=>{
  await login(page);const leftovers={};
  for(const path of pages){await page.goto(path);await page.waitForLoadState('networkidle');await page.waitForTimeout(300);const found=await dutchWords(page);if(found.length)leftovers[path]=found}
  expect(leftovers).toEqual({});
});

test('enkele export toont Engelse meldingen en datum',async({page})=>{
  await page.route('**/api/query/studies',route=>route.fulfill({json:{studies:[{StudyInstanceUID:'1.1',StudyID:'1001',StudyDate:'20250314',StudyDescription:'CT Thorax',ModalitiesInStudy:'CT'},{StudyInstanceUID:'1.2',StudyID:'1002',StudyDate:'',StudyDescription:'',ModalitiesInStudy:'MR'}]}}));
  await page.route('**/api/query/series',route=>route.fulfill({json:{series:[{SeriesInstanceUID:'1.1.1',SeriesNumber:'1',SeriesDescription:'',Modality:'CT',NumberOfSeriesRelatedInstances:'3',DescriptionLookup:'CGET'}]}}));
  await login(page);await page.fill('#patientId','TEST');await page.click('#searchForm button[type="submit"]');
  await expect(page.locator('#studyCount')).toHaveText('2 of 2 studies shown');
  await page.locator('.study-check').first().check();await page.fill('#filterModality','MR');
  await expect(page.locator('#hiddenSelectionWarning')).toHaveText('Note: 1 selected study is hidden by the filter and will still be included in the export.');
  await page.click('#clearStudyFilters');await page.check('#useAnonymousPatient');
  await expect(page.locator('#newPatientId')).toHaveValue('ANONYMOUS');
  expect(await dutchWords(page)).toEqual([]);
});

test('taalkeuze schakelt terug naar Nederlands',async({page})=>{
  await login(page);await page.selectOption('[data-language-switch]','nl');await page.waitForLoadState('load');
  await expect(page.locator('h1')).toHaveText('Enkele export');
  await page.selectOption('[data-language-switch]','en');await expect(page.locator('h1')).toHaveText('Single export');
});
