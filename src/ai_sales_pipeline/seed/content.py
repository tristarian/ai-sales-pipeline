"""Word lists and phrase pools for the seed generator. ASCII only (PDF core fonts are latin-1)."""

from __future__ import annotations

FIRM = "Harbor Lane Studio"
FIRM_EMAIL = "sales@harborlane.example.com"
OWNERS = ["Priya Nair", "Tom Hadley", "Mei Chen", "Luis Ortega", "Hannah Bell", "Dev Patel"]

FIRST = """Adam Beth Carlos Diana Elliot Fatima Grace Hugo Imani Jonas Talia Liam Maya Noah Olivia Pavel Quinn Rosa Sam Tara
Umar Vera Wes Ximena Yusuf Zoe Aaron Bianca Caleb Dorothy Ethan Freya Gabriel Helen Ivan Julia Kofi Lena Marcus Nadia Owen
Paula Raj Sonia Tobias Uma Victor Wendy Yara Zane Amara Bruno Chloe Dmitri Esther Felix Greta Harvey Irene Jamal Katya Leon
Marta Nils Opal Priscilla Rafael Simone Theo Una Viktor Willa""".split()
LAST = """Abbott Banerjee Castillo Dawson Eriksen Fontaine Gallagher Hartley Ibrahim Jansen Kowalski Lindqvist Mbeki Novak
Okafor Petrov Quintero Rasmussen Sandhu Takahashi Underhill Varga Whitfield Xu Yamada Zielinski Ashworth Bellamy Calloway
Donovan Eastwood Fairbanks Gunnarsson Hollis Iverson Jacobsen Kaplan Lockhart Montague Nakamura OBrien Pemberton Quayle
Rutherford Sinclair Thackeray Ullmann Vance Wexler Yardley Zimmer Armstrong Beaumont Chandra Delgado Everett Farrow
Goldberg Holloway Imbert Jorgensen Kessler Lambert Moreau Nwosu Ortiz Prescott Reyes Santos Tran""".split()

ORG_A = """Alder Brightwater Cinder Dunmore Eastgate Fernhill Granite Harbourside Ironbridge Juniper Kestrel Larchmont Meridian
Northfield Oakhurst Pinecrest Quarry Ridgeway Stonebridge Thornton Upland Valemont Westbrook Yarrow Ashgrove Birchwood
Copperfield Driftwood Elmstead Foxglove""".split()
ORG_B = [
    ("Logistics", "logistics"), ("Dental Group", "healthcare"), ("Foods", "food and beverage"),
    ("Engineering", "engineering"), ("Legal LLP", "legal services"), ("Health Partners", "healthcare"),
    ("Builders", "construction"), ("Energy", "energy"), ("Insurance Brokers", "insurance"), ("Retail", "retail"),
    ("Education Trust", "education"), ("Property Group", "real estate"), ("Manufacturing", "manufacturing"),
    ("Travel", "travel"), ("Financial Services", "financial services"), ("Veterinary Group", "veterinary"),
    ("Media", "media"), ("Wholesale", "wholesale"), ("Architects", "architecture"), ("Hospitality", "hospitality"),
]
# city, country code, currency
PLACES = [
    ("Austin", "US", "USD"), ("Denver", "US", "USD"), ("Columbus", "US", "USD"), ("Portland", "US", "USD"),
    ("Raleigh", "US", "USD"), ("Leeds", "GB", "GBP"), ("Bristol", "GB", "GBP"), ("Glasgow", "GB", "GBP"),
    ("Utrecht", "NL", "EUR"), ("Lyon", "FR", "EUR"), ("Cologne", "DE", "EUR"), ("Toronto", "CA", "CAD"),
    ("Calgary", "CA", "CAD"),
]
SIZE_BANDS = ["1-10", "11-50", "51-200", "201-500", "501-1000"]

SENIOR_TITLES = ["Chief Operating Officer", "VP of Operations", "Head of IT", "Finance Director", "Managing Director",
                 "Director of Marketing", "Chief Financial Officer", "General Manager"]
JUNIOR_TITLES = ["Project Coordinator", "Operations Analyst", "IT Support Lead", "Marketing Executive", "Office Manager",
                 "Procurement Assistant", "Business Analyst", "Customer Success Associate"]

# (kind, scope phrases, deliverables pool)
PROJECTS = [
    ("website redesign",
     ["a full redesign of our public website", "a rebuild of our marketing site on a modern CMS",
      "a refreshed customer-facing website with a new content model"],
     ["site map and page templates", "responsive design system", "CMS migration of existing pages",
      "accessibility audit report", "analytics and tag setup", "editor training session",
      "launch checklist and handover notes", "redirect map for retired URLs"]),
    ("crm migration",
     ["a migration from our legacy CRM to a cloud platform", "consolidating three customer databases into one CRM",
      "moving our sales records to a new CRM with cleaned data"],
     ["data mapping workbook", "cleaned and de-duplicated contact export", "migration runbook",
      "user acceptance test plan", "role and permission matrix", "staff training sessions", "rollback plan",
      "post-migration reconciliation report"]),
    ("data warehouse",
     ["a reporting warehouse built on our existing databases", "a central data warehouse with weekly management dashboards",
      "an analytics layer over our finance and operations data"],
     ["source system inventory", "warehouse schema and load jobs", "data quality checks", "management dashboard pack",
      "metric definitions glossary", "refresh schedule and monitoring", "admin and support guide"]),
    ("mobile app",
     ["a customer-facing mobile app for appointment booking", "an internal field-service app for our technicians",
      "a loyalty app with push notifications"],
     ["clickable prototype", "iOS and Android builds", "back-end API", "app store submission support",
      "crash and usage reporting", "user test findings", "release playbook"]),
    ("marketing automation",
     ["automating our lead nurture emails and scoring", "marketing automation across web forms and newsletters",
      "a lifecycle email programme tied to our CRM"],
     ["lead scoring model", "email template library", "five nurture journeys", "form and CRM integration",
      "reporting dashboard", "list hygiene audit", "team training"]),
    ("compliance review",
     ["a security and compliance readiness review", "a gap analysis against ISO 27001 controls",
      "a data-protection audit of our customer systems"],
     ["control gap register", "risk assessment report", "remediation roadmap", "policy pack",
      "staff awareness briefing", "evidence checklist for the auditors", "executive summary"]),
    ("customer portal",
     ["a self-service customer portal for invoices and orders", "a client portal for document exchange and approvals",
      "an online account area with order tracking"],
     ["portal wireframes", "single sign-on integration", "invoice and order views", "document upload and approval flow",
      "admin console", "penetration test summary", "support runbook"]),
    ("systems integration",
     ["integrating our inventory system with the online store", "connecting our ERP to the shipping and invoicing tools",
      "syncing stock levels across our warehouse and web shop"],
     ["integration design document", "sync service with retry logic", "error alerting", "test environment setup",
      "reconciliation report", "cutover plan", "operations handbook"]),
    ("process automation",
     ["automating our manual onboarding paperwork", "replacing spreadsheet-based approvals with a workflow tool",
      "digitising our purchase-order process end to end"],
     ["process map of the current flow", "workflow build and configuration", "approval rules matrix",
      "audit trail reporting", "user guides", "hypercare support period"]),
    ("e-learning",
     ["a staff e-learning programme with tracked completion", "an onboarding course library for new hires",
      "a compliance training platform with certificates"],
     ["learning needs analysis", "course storyboards", "six interactive modules", "quiz bank and certificates",
      "LMS setup and reporting", "facilitator guide"]),
    ("brand refresh",
     ["a brand refresh including logo, guidelines and templates", "a naming and visual identity project for a new product line",
      "a rebranding of our stationery, signage and web presence"],
     ["brand strategy summary", "logo suite", "colour and typography guidelines", "document and slide templates",
      "social media kit", "signage artwork"]),
    ("support knowledge base",
     ["a support knowledge base with a triage assistant", "a help-centre rebuild with search and ticket deflection",
      "a customer help centre with guided troubleshooting"],
     ["content audit", "article templates", "search tuning", "triage rules", "agent handover notes",
      "monthly performance report"]),
    ("cloud migration",
     ["moving our on-premise servers to the cloud", "migrating three internal apps to managed hosting",
      "a lift-and-shift of our file and database servers"],
     ["landing zone design", "migration waves plan", "backup and recovery tests", "cost forecast",
      "network and access diagram", "decommissioning checklist"]),
    ("reporting dashboards",
     ["executive dashboards for sales and delivery", "a KPI scorecard for our regional managers",
      "self-service reporting for the finance team"],
     ["KPI definitions workshop", "dashboard build", "data refresh pipeline", "user access model",
      "training for report owners", "handover documentation"]),
]

CONSTRAINTS = [
    "all data must stay within the EU", "no downtime during business hours", "must integrate with our existing single sign-on",
    "work must be finished before the annual audit", "only vendors with cyber insurance will be considered",
    "the solution must meet WCAG 2.1 AA", "no new software licences beyond existing contracts",
    "staff are unavailable for workshops in the last week of each month", "all work done by named staff with no subcontracting",
    "a weekly written status report is required", "payment in three milestones with nothing upfront",
    "the solution must run on our existing Microsoft 365 tenant", "source code and documentation must be handed over",
    "our legal team must review all customer-facing copy", "no changes to production systems on Fridays",
    "fixed price with no time-and-materials billing",
]

BACKGROUND = [
    "We are a family-run business that has grown steadily over the last decade and our systems have not kept pace.",
    "Our team has outgrown the tools we started with, and manual work is now slowing everyone down.",
    "After a difficult year we are investing in the parts of the business that customers see every day.",
    "Several teams currently keep their own spreadsheets, which leads to duplicated effort and mistakes.",
    "The leadership team agreed this is a priority for the coming year.",
    "We have worked with outside consultants before, with mixed results, so clear communication matters to us.",
    "Customers have told us repeatedly that dealing with us is harder than it should be.",
]
SUBMISSION = [
    "Proposals should be no longer than 10 pages and written in plain language.",
    "Please include two references from similar projects and a named project lead.",
    "Questions can be sent by email and answers will be shared with all invited vendors.",
    "We will shortlist up to three vendors and invite each to a short presentation.",
    "Please state your assumptions clearly and list anything you consider out of scope.",
    "Proposals that do not follow this structure may be set aside without review.",
]
VAGUE = {
    "scope": ["More detail on the work itself will follow once we have spoken.", "We would like to talk through the exact scope with you."],
    "deliverables": ["The list of deliverables is still to be agreed.", "We expect you to propose what the deliverables should be."],
    "budget": ["Budget has not been confirmed yet.", "We would rather discuss budget on a call.", "No budget figure has been approved at this stage."],
    "dates": ["Timing is flexible at this stage.", "We have not fixed a timeline yet."],
    "decision_makers": ["The decision group is still to be confirmed.", "Who signs this off is not settled."],
    "constraints": ["Requirements beyond the above will be shared later."],
}
EMAIL_SUBJECTS = ["Project enquiry", "Following up on our call", "Quick question about a project", "Request for quote",
                  "Brief for your review", "Looking for a partner", "Can you help with this?", "Enquiry from our team",
                  "Intro and a few details", "Proposal request", "Re: your website enquiry form"]
NOTE_TITLES = ["Discovery call", "Intro call", "Scoping meeting", "Follow-up call", "Kick-off prep call", "Requirements chat", "Site visit"]
SIGNOFFS = ["Kind regards", "Best", "Thanks", "Regards", "Many thanks", "Cheers"]
