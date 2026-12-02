const {test,expect}=require('@playwright/test');
async function login(page){await page.goto('/login');await page.fill('#username','beheer');await page.fill('#password','BrowserAdmin1234');await Promise.all([page.waitForURL('/'),page.click('button[type="submit"]')])}

const studies=[
  {StudyInstanceUID:'1.1',StudyID:'1001',StudyDate:'20250314',StudyDescription:'CT Thorax',ModalitiesInStudy:'CT\\SR'},
  {StudyInstanceUID:'1.2',StudyID:'1002',StudyDate:'20261202',StudyDescription:'MR Knie links',ModalitiesInStudy:'MR'},
  {StudyInstanceUID:'1.3',StudyID:'2003',StudyDate:'20250320',StudyDescription:'X Thorax staand',ModalitiesInStudy:'CR'},
  {StudyInstanceUID:'1.4',StudyID:'2004',StudyDate:'',StudyDescription:'Onbekende datum',ModalitiesInStudy:'OT'},
  {StudyInstanceUID:'1.5',StudyID:'1005',StudyDate:'20240101',StudyDescription:'CT Abdomen',ModalitiesInStudy:'CT'},
];

async function openStudies(page){
  await page.route('**/api/query/studies',route=>route.fulfill({json:{studies}}));
  await page.route('**/api/query/series',async route=>{const uid=JSON.parse(route.request().postData()).study_uid;await route.fulfill({json:{series:[{SeriesInstanceUID:`${uid}.1`,SeriesNumber:'1',SeriesDescription:'Serie',Modality:'CT',NumberOfSeriesRelatedInstances:'1'}]}})});
  await login(page);await page.fill('#patientId','TEST');await page.click('#searchForm button[type="submit"]');
  await expect(page.locator('#studies .study')).toHaveCount(5);
}
const titles=page=>page.locator('#studies .study:not([hidden]) .study-title').allTextContents();

test('onderzoeken tonen NL-datum en zijn standaard op datum gesorteerd',async({page})=>{
  await openStudies(page);
  expect(await titles(page)).toEqual(['MR Knie links','X Thorax staand','CT Thorax','CT Abdomen','Onbekende datum']);
  await expect(page.locator('#studies .study').first()).toContainText('02-12-2026');
  await page.selectOption('#sortStudies','asc');
  expect(await titles(page)).toEqual(['CT Abdomen','CT Thorax','X Thorax staand','MR Knie links','Onbekende datum']);
});

test('filters met wildcards werken samen',async({page})=>{
  await openStudies(page);
  await page.fill('#filterDescription','*thorax');
  expect(await titles(page)).toEqual(['CT Thorax']);
  await page.fill('#filterDescription','thorax');
  expect(await titles(page)).toEqual(['X Thorax staand','CT Thorax']);
  await page.fill('#filterDate','*-03-2025');await page.fill('#filterModality','ct');
  expect(await titles(page)).toEqual(['CT Thorax']);
  await expect(page.locator('#studyCount')).toHaveText('1 van 5 onderzoeken zichtbaar');
  await page.click('#clearStudyFilters');
  await page.fill('#filterStudyId','1??5');
  expect(await titles(page)).toEqual(['CT Abdomen']);
});

test('selectie blijft juist na sorteren en verborgen selectie geeft waarschuwing',async({page})=>{
  await openStudies(page);
  await page.locator('#studies .study',{hasText:'CT Thorax'}).locator('.study-check').check();
  await expect(page.locator('#studies .study',{hasText:'CT Thorax'}).locator('.series-check')).toBeChecked();
  await page.selectOption('#sortStudies','asc');
  await page.fill('#filterDescription','knie');
  await expect(page.locator('#hiddenSelectionWarning')).toBeVisible();
  await expect(page.locator('#summary')).toContainText('buiten het filter');
  let body=null;
  await page.route('**/api/jobs',async route=>{if(route.request().method()==='POST'){body=JSON.parse(route.request().postData());await route.fulfill({status:201,json:{id:'abcdef12-0000',status:'queued',file_name:'P1_NAAM.zip'}})}else await route.fallback()});
  await page.fill('#newPatientId','P1');await page.fill('#newPatientName','NAAM');await page.check('#confirmExport');await page.click('#startExport');
  await expect(page.locator('#message')).toHaveText('Export in de wachtrij geplaatst: P1_NAAM');
  expect(body.selection).toEqual([{study_id:'1001',study_uid:'1.1',series_uid:'1.1.1'}]);
});
