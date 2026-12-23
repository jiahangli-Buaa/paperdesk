// EM replaces its nested login frame when it navigates to the author session.
const frameNavigation = error => /frame (?:was|has been) detached|execution context was destroyed|cannot find context with specified id/i.test(error.message);

// Recognize the login form and author pages across EM's top page and content frame.
export async function ensureEditorialManagerLogin(page, input, {
  dismissCookies = async () => {}, onStage = () => {}, timeout = input.interactive ? 120000 : 20000
} = {}) {
  let deadline = Date.now() + timeout, submissions = 0;
  const submittedDocuments = new WeakMap(), openedDocuments = new WeakMap();
  try {
    while (Date.now() < deadline) {
      if (page.isClosed()) throw new Error('login_incomplete');
      try {
        await dismissCookies();
        const frames = page.frames();
        for (const frame of frames) {
          if (await frame.locator('#logoutLink').isVisible().catch(() => false) ||
              await frame.getByRole('link', {name: /^Logout$/i}).first().isVisible().catch(() => false) ||
              await frame.getByRole('heading', {name: 'Author Main Menu', exact: true}).filter({visible:true}).first().isVisible().catch(() => false) ||
              await frame.locator('#datatable').isVisible().catch(() => false)) return;
        }
        {
          let formFound = false;
          for (const frame of frames) {
            // Elsevier journals can hide their EM password form in a closed disclosure.
            const passwordDisclosure = frame.locator('details:not([open]) > summary')
              .filter({hasText: /Alternatively, use your username and password/i}).first();
            if (await passwordDisclosure.isVisible().catch(() => false)) await passwordDisclosure.click();
            const password = frame.locator('input[type="password"]:visible').first();
            const username = frame.locator('input[name="username" i]:visible, input[id="username" i]:visible').first();
            const authorLogin = frame.getByRole('button', {name: /^Author Login$/i}).first();
            if (!await password.isVisible().catch(() => false) || !await username.isVisible().catch(() => false) ||
                !await authorLogin.isVisible().catch(() => false)) continue;
            formFound = true;
            // With an interactive window, the user can finish login themselves.
            if (!input.username || !input.password) break;
            const documentTime = await frame.evaluate(() => performance.timeOrigin);
            if (submittedDocuments.get(frame) === documentTime) continue;
            if (submissions >= 2) throw new Error('login_incomplete');
            onStage('credentials');
            await username.fill(input.username);
            await password.fill(input.password);
            submittedDocuments.set(frame,documentTime);
            submissions++;
            onStage('signed-in');
            deadline = Date.now() + (input.interactive ? 120000 : 30000);
            await authorLogin.click();
            break;
          }
          if (!formFound) {
            for (const frame of frames) {
              const login = frame.getByRole('link', {name: /^Login$/i}).first();
              if (await login.isVisible().catch(() => false)) {
                const documentTime = await frame.evaluate(() => performance.timeOrigin);
                if (openedDocuments.get(frame) === documentTime) continue;
                openedDocuments.set(frame,documentTime);
                await login.click();
                break;
              }
            }
          }
        }
      } catch (error) {
        // A successful login may detach the frame during a cookie check or click.
        if (!frameNavigation(error)) throw error;
      }
      await page.waitForTimeout(250);
    }
    throw new Error('login_incomplete');
  } finally {
    input.password = '';
  }
}

export {openEditorialManagerAuthorMenu} from './editorial_manager_queues.mjs';
