const navigating = error => /execution context was destroyed|cannot find context|frame (?:was|has been) detached/i.test(error.message);

export const scholarOneAuthorLink = page => page.locator('a').filter({hasText: /^\s*Author\s*$/}).filter({visible: true}).first();

export async function ensureScholarOneLogin(page, input, {onStage = () => {}, loginMessage = () => '',
  timeoutMs = input.interactive ? 120000 : 45000, verificationWaitMs = input.interactive ? 120000 : 12000} = {}) {
  const deadline = Date.now() + timeoutMs;
  let generation = 0, submittedGeneration = -1, submissions = 0;
  let verifyingSince = null;
  const navigation = frame => { if (frame === page.mainFrame()) generation++; };
  page.on('framenavigated', navigation);
  try {
    while (Date.now() < deadline && !page.isClosed()) {
      try {
        if (await scholarOneAuthorLink(page).isVisible()) return;
        const title = await page.title();
        if (/Just a moment|请稍候/i.test(title)) {
          // The site's automatic browser check can briefly replace the login
          // page. Let it finish normally; no challenge control is operated here.
          if (verifyingSince === null) { verifyingSince = Date.now(); onStage('verification'); }
          if (Date.now() - verifyingSince >= verificationWaitMs) throw new Error('verification_pending');
          await page.waitForTimeout(150);
          continue;
        }
        if (verifyingSince !== null) { verifyingSince = null; onStage('login'); }
        const notice = loginMessage() + ' ' + await page.locator('#loginError, #WEB_VALIDATION_DIV, #notificationDiv')
          .allTextContents().then(values => values.join(' '));
        if (/incorrect|invalid|not match/i.test(notice) && /password|user.?id|username/i.test(notice)) throw new Error('credentials_rejected');
        if (/account.*(?:locked|disabled|suspend)/i.test(notice)) throw new Error('account_unavailable');
        // ScholarOne can replace the login document during its initial session
        // redirects. Wait for that document's real click handler before filling.
        const ready = await page.evaluate(() => {
          const visible = element => element && element.getClientRects().length > 0;
          const events = window.jQuery?._data(document, 'events');
          return visible(document.querySelector('#USERID')) && visible(document.querySelector('#PASSWORD')) &&
            document.querySelector('[name="PAGE_LOADED_FLAG"]')?.value === 'Y' &&
            typeof window.login === 'function' && events?.click?.some(event => event.selector === '#logInButton');
        });
        if (ready && generation !== submittedGeneration) {
          if (!input.username || !input.password) {
            if (!input.interactive) throw new Error('login_incomplete');
          } else {
            if (submissions >= 2) throw new Error('login_incomplete');
            onStage('credentials');
            await page.locator('#USERID').fill(input.username);
            await page.locator('#PASSWORD').fill(input.password);
            submittedGeneration = generation;
            submissions++;
            await page.locator('#logInButton').click({noWaitAfter: true});
            onStage('signed-in');
          }
        }
      } catch (error) {
        if (!navigating(error)) throw error;
      }
      await page.waitForTimeout(150);
    }
    throw new Error(verifyingSince === null ? 'login_incomplete' : 'verification_pending');
  } finally {
    page.off('framenavigated', navigation);
    input.password = '';
  }
}
