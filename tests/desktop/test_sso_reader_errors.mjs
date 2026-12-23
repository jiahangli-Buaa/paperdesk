import assert from 'node:assert/strict';
import {ssoReaderErrorCode} from '../../src/readers/sso_reader_errors.mjs';

const navigation = new Error('page.goto: Timeout 40000ms exceeded.');
navigation.name = 'TimeoutError';
assert.equal(ssoReaderErrorCode(navigation,'login'),'site_unavailable');
const element = new Error('locator.waitFor: Timeout 20000ms exceeded.');
element.name = 'TimeoutError';
assert.equal(ssoReaderErrorCode(element,'elsevier'),'read_incomplete');
assert.equal(ssoReaderErrorCode(element,'orcid'),'read_incomplete');
assert.equal(ssoReaderErrorCode(new Error('sso_login_required'),'elsevier'),'sso_login_required');
assert.equal(ssoReaderErrorCode(new Error('elsevier_credentials_rejected'),'elsevier'),'elsevier_credentials_rejected');
assert.equal(ssoReaderErrorCode(new Error('orcid_authorization_required'),'orcid'),'orcid_authorization_required');
console.log('PASS: observed SSO navigation timeout retries without reporting a missing password; explicit auth requirements preserved');
