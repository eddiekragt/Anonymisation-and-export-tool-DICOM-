DICOM LDAP/AD GROUP TEST
(Nederlandse versie: LEESMIJ.txt)

This is a separate test tool. It changes nothing in the anonymisation export and
writes nothing to Active Directory.

HOW IT WORKS
1. Start START-GROEPENTEST.bat.
2. Choose the same TLS method that worked with the earlier LDAP test.
3. Sign in with the AD account to be tested.
4. The tool reads the memberOf attribute directly, the same group source that
   Get-ADUser -Properties MemberOf uses.
5. The tool then also follows parent groups and shows all groups found.

The password is not stored or logged. The full technical output is in
logs\ldap-test-*.log. If no AD groups appear, the lines memberOf_count,
Direct_memberOf_count and Server_chain_count are the most relevant.
The line Returned_attribute_names shows exactly which spelling the LDAP
server uses for the attributes.
The attribute lists are sent explicitly as .NET string[] for compatibility
with Windows PowerShell 5.1.

Default values (adjust them in the param() block at the top of LDAP-GROEPEN.ps1
or pass them as parameters):
- Server: ldap.example.invalid
- Realm: example.invalid
- Search base: DC=example,DC=invalid
- StartTLS: port 389
- LDAPS: port 636
