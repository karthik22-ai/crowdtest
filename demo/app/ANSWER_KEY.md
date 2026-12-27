# Shiftwell: planted problems

A fictional staff rota app behind a sign-in. Its made-up test account is `dana@shiftwell.test` / `demo-rota-2027`; it works only in this demo, and data stays in each visitor's browser.

1. **Time off**: Save says "Saved", but the request never appears under "Your requests".
2. **Time off balance**: 12 days on Home, 9 days on Time off.
3. **Open shifts**: Home says 3, but Shifts lists 5.
4. **Export rota**: nothing happens. It raises a script error.
5. **Ask for a swap**: stays on "Loading..." for ever. The request fails with error 404.
6. **Status codes** APR, PND and UNF are never explained.
7. **Add a shift** accepts an end time before the start and shows negative hours.
8. **Team search** only matches exact capitals, and shows an empty table without a message.
9. **Add someone** without a role says "Invalid input (E_207)" and does not name the field.
10. **Settings** are lost unless you find a tiny "Apply" far below, and nothing says they were saved or lost.
