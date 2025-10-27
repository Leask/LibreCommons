import type { Metadata } from 'next'
import ReactMarkdown from 'react-markdown'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'

export const metadata: Metadata = {
  title: 'Terms & Conditions',
}

const TERMS_MD = `**L42 Ltd. API Terms of Use**

***Effective Date: 22 October 2025***

These API Terms of Use ("**Terms**") govern your access to and use of the L42 Ltd. API and its associated services (the "**API**"). By accessing or using our API, you agree to be legally bound by these Terms.

### **1. Definitions**

* "**Company**", "**we**", or "**us**" refers to L42 Ltd., also trading as Intelligent Internet, a company incorporated under the laws of England and Wales.  
* "**Developer**" or "**you**" means the individual or legal entity using the API.  
* "**API Client**" means any application, service, or product developed by you that accesses our API.

### **2. License Grant**

We grant you a limited, non-exclusive, non-transferable, non-sublicensable license to use the API solely for integrating our services into your Application in accordance with these Terms and applicable documentation.

You must not sell, lease, license, or sublicense the API or any derivative works based on it to any third party without our prior written consent.

### **3. Registration and API Key**

You must register for access to the API and obtain an API Key. You are solely responsible for maintaining its confidentiality and security. API Keys must not be embedded in open-source code or shared with unauthorised parties.

### **4. Usage Restrictions**

You must not:

* Use the API in any way that violates law or third-party rights.  
* Reverse engineer or derive source code from the API.  
* Store, cache, scrape, or clone the API data without express permission.  
* Use the API to develop, benchmark, or train models that compete with or replicate L42 Ltd.'s services or features.  
* Disable, bypass, or interfere with any safety settings, moderation layers, or technical safeguards embedded in the API.  
* Use the API in high-risk sectors, including but not limited to healthcare, financial services, transportation, legal services, emergency response, or any safety-critical application, without our prior written consent.  
* Exceed usage limits without prior written approval.  
* Misrepresent your identity or the purpose of use.  
* Modify, obscure, or remove any branding, trademark, or copyright notice included in API responses.

### **5. Data Collection, Processing, and Portability**

If your use of the API involves processing personal data:

* You must comply with all applicable data protection laws (including UK GDPR).  
* You must have a valid privacy policy that clearly describes what data is collected, how it is used, and shared.  
* You must enable users to export their data easily and without undue delay.  
* You must not share personal data with unauthorised third parties.  
* We may engage in an anonymised, human-based review of input/output data solely for quality assurance and safety, provided such data is not part of any enterprise or paid plan.

See Data Processing Agreement (DPA) below for applicable conditions.

### **6. Intellectual Property**

All rights, title, and interest in the API and data belong to L42 Ltd. or its licensors. You acquire no ownership or implied rights.

If you submit content through the API, you grant us a perpetual, irrevocable, worldwide, royalty-free licence to use it solely for the purpose of maintaining and improving the API.

### **7. Branding and Attribution**

Where required, you must include branding such as "Powered by L42 Ltd." and comply with our trademark guidelines. No partnership or endorsement is implied unless explicitly agreed in writing.

### **8. Security**

You must implement reasonable technical and organisational measures to protect API data and user information against unauthorised access or breach.

### **9. Termination**

We may suspend or terminate your access if:

* You breach these Terms;  
* You exceed authorised usage;  
* Your actions create security or reputational risk;  
* Required by law.

Upon termination, you must cease use and delete all data obtained via the API.

### **10. Warranties and Liability**

The API is provided “as is” and services include experimental technology. While we strive for accuracy, completeness, and reliability, L42 Ltd.’s APIs and services may generate incorrect, offensive or incomplete outputs, including through the use of AI models, that are not representative of L42 Ltd.'s views. You are responsible for evaluating the accuracy of outputs and should not rely on them as professional, legal, medical, or financial advice. Use discretion before relying on, publishing, or otherwise using content provided by the API and services.

We disclaim all warranties to the fullest extent permitted by law.

To the extent permitted by law, our total liability is limited to the amount paid by you for API access in the 6 months prior to the claim. We are not liable for indirect, special, or consequential damages.

### **11. Indemnification**

You agree to indemnify and hold harmless L42 Ltd. from any claims, damages, or losses arising from:

* Your misuse of the API;  
* Your breach of these Terms;  
* Data or content submitted by you or your end users.

### **12. Governing Law and Dispute Resolution**

These Terms are governed by the laws of England and Wales. Disputes shall be subject to the exclusive jurisdiction of the courts of London.

### **13. Modifications**

We may update these Terms with 30 days’ notice. Continued use after updates constitutes acceptance.

### **14. Contact**

For legal or compliance inquiries, contact: [*legal@ii.inc*](mailto:legal@ii.inc) *and [IT Admin](mailto:it@ii.inc)*

 **Data Processing Agreement (DPA)**

**1. Purpose**

* This DPA supplements the API Terms and sets out obligations regarding personal data.

**2. Definitions**

* "Controller", "Processor", "Data Subject", and "Personal Data" have meanings as defined under UK GDPR.

**3. Roles**

* You act as Controller.  
* L42 Ltd. acts as Processor.

**4. Obligations of the Processor**

* Process data only on written instructions.  
* Ensure confidentiality of personnel.  
* Implement appropriate security measures.  
* Assist the Controller in responding to data subject rights.  
* Delete or return all data at end of services.  
* Maintain records of processing.  
* Allow audits and inspections upon reasonable notice.

**5. Sub-processors**

* We will inform you of any new sub-processors and allow objections within 14 days.

**6. International Transfers**

* Data transfers outside the UK/EEA will be protected using Standard Contractual Clauses or equivalent safeguards.

**7. Duration**

* This DPA remains in force while we process personal data on your behalf under the API Terms.

**8. Contact for Data Protection Matters**

* [*legal@ii.inc*](mailto:legal@ii.inc) *and [IT Admin](mailto:it@ii.inc)*

***Owner: IT Department***  
***Last Updated: 22 October 2025***  
`;

export default function TermsAndConditionsPage() {
  return (
    <div className="container mx-auto px-4 py-10">
      <div className="max-w-4xl mx-auto">
        <Card className="border border-white/10 bg-[#101917] text-foreground dark:text-white">
          <CardHeader className="space-y-2">
            <CardTitle className="text-foreground dark:text-white text-2xl">Terms & Conditions</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white prose-pre:text-foreground dark:prose-pre:text-white prose-blockquote:text-foreground dark:prose-blockquote:text-white prose-a:text-primary hover:prose-a:text-primary/80 prose-ul:text-foreground dark:prose-ul:text-white prose-ol:text-foreground dark:prose-ol:text-white prose-li:text-foreground dark:prose-li:text-white prose-ul:marker:text-foreground/70 prose-ol:marker:text-foreground/70">
              <ReactMarkdown>{TERMS_MD}</ReactMarkdown>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
