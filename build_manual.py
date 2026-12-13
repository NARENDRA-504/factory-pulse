from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from pathlib import Path

ROOT=Path(r'C:\Users\NARENDRA\OneDrive\Documents\ChatGPT\AI Simulator')
ASSETS=ROOT/'manual_assets'
OUT=ROOT/'FactoryPulse_Simulator_User_Manual.docx'
doc=Document()
sec=doc.sections[0]
sec.top_margin=Inches(.65); sec.bottom_margin=Inches(.65); sec.left_margin=Inches(.78); sec.right_margin=Inches(.78)
styles=doc.styles
styles['Normal'].font.name='Aptos'; styles['Normal'].font.size=Pt(10); styles['Normal'].font.color.rgb=RGBColor(48,60,72)
styles['Normal'].paragraph_format.space_after=Pt(6)
for s,size,col in [('Title',30,'102A43'),('Heading 1',20,'102A43'),('Heading 2',13,'087F8C'),('Heading 3',11,'087F8C')]:
 st=styles[s]; st.font.name='Aptos Display'; st.font.size=Pt(size); st.font.bold=True; st.font.color.rgb=RGBColor.from_string(col)
 st.paragraph_format.space_before=Pt(11); st.paragraph_format.space_after=Pt(5)
# header/footer
header=sec.header.paragraphs[0]; header.text='FACTORYPULSE  /  MACHINE & IoT SIMULATOR'; header.style='Caption'; header.runs[0].font.color.rgb=RGBColor(8,127,140)
footer=sec.footer.paragraphs[0]; footer.alignment=WD_ALIGN_PARAGRAPH.RIGHT
r=footer.add_run('USER MANUAL  •  LOCAL DEMO  |  '); r.font.size=Pt(8); r.font.color.rgb=RGBColor(100,115,130)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); footer._p.append(fld)

def p(text='',style=None,boldlead=None):
 para=doc.add_paragraph(style=style)
 if boldlead and text.startswith(boldlead):
  para.add_run(boldlead).bold=True; para.add_run(text[len(boldlead):])
 else: para.add_run(text)
 return para

def bullet(text): doc.add_paragraph(text,style='List Bullet')
def image(name,width=6.85):
 para=doc.add_paragraph(); para.alignment=WD_ALIGN_PARAGRAPH.CENTER
 para.add_run().add_picture(str(ASSETS/name),width=Inches(width))
 return para

def caption(text):
 para=doc.add_paragraph(); para.alignment=WD_ALIGN_PARAGRAPH.CENTER
 run=para.add_run(text); run.italic=True; run.font.size=Pt(8); run.font.color.rgb=RGBColor(96,112,128)

def code(text):
 para=doc.add_paragraph(); para.paragraph_format.left_indent=Inches(.18); para.paragraph_format.space_before=Pt(3); para.paragraph_format.space_after=Pt(8)
 run=para.add_run(text); run.font.name='Consolas'; run.font.size=Pt(9); run.font.color.rgb=RGBColor(18,69,85)

# Cover + overview
para=doc.add_paragraph(style='Title'); para.paragraph_format.space_before=Pt(75); para.add_run('FactoryPulse Simulator')
p('User manual and operator guide',style='Subtitle')
p('A practical guide to starting the local application, choosing a FactoryPulse machine, generating telemetry, injecting test conditions, and reviewing stored data.')
p('Version 1.0  |  Local demonstration environment')
doc.add_paragraph()
image('dashboard.png',5.8); caption('Current simulator dashboard for canonical machine MCH-001. All displayed telemetry is simulated.')
p('What this app does',style='Heading 1')
p('The simulator acts as a virtual machine and IoT data source. It loads the same 400 machine IDs and names as FactoryPulse from the canonical machine-name.json master. It generates changing sensor readings, can simulate selected faults and data-quality problems, and stores raw readings in a local SQLite database. Use the web console to operate it and inspect what it produces.')
p('Outbound delivery is disabled by default. When the receiving platform publishes its API contract, an operator can configure the backend outbox to send simulated readings. FactoryPulse must acknowledge each accepted record before it is marked delivered. The simulator does not provide machine-learning analysis, incident handling, SOP guidance, or maintenance work orders.')
p('At a glance',style='Heading 2')
for x in ['Choose from 400 canonical FactoryPulse CNC machines, with their IDs, names, types, plants, shop floors, and lines.','Start, pause or resume, stop, reset, and manually request telemetry.','Apply one of eight simulated fault scenarios, inject configurable noise, or change simulation speed.','Run built-in demos; review live sensor cards, time-series charts, telemetry rows, and simulation events.','Keep simulated telemetry in local SQLite and optionally queue it for an explicitly configured receiver.']: bullet(x)

# Start

doc.add_page_break(); p('1  Start the application',style='Heading 1')
p('Run the backend and frontend in two separate VS Code terminals. Keep both terminal processes running while you use the browser.')
p('Backend terminal',style='Heading 2')
p('In VS Code, open Terminal → New Terminal, then enter the backend folder:')
code('cd backend')
p('Start FastAPI using the project virtual-environment interpreter:')
code(r'.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000')
p('This command uses Python from .venv directly; it does not activate the environment in the shell. Wait for “Application startup complete.” The API is at http://127.0.0.1:8000.')
p('Frontend terminal',style='Heading 2')
p('Create a second terminal at the project root, then enter the frontend folder:')
code('cd frontend')
p('Start the Vite web console:')
code(r'.\node_modules\.bin\vite.cmd --host 127.0.0.1 --port 5173')
p('Open http://127.0.0.1:5173 in your browser. For API documentation, open http://127.0.0.1:8000/docs. If either command reports that its executable or folder is missing, check that the terminal is in the correct folder and that the project dependencies and virtual environment are installed.')
p('Connection check',style='Heading 2')
p('The dashboard should show Machine Simulator CONNECTED and Local Database CONNECTED. Telemetry push DISABLED is expected until a receiver URL and contract are confirmed. Visiting the API root http://127.0.0.1:8000 may show “Not Found”; use /docs or the documented /api/v1 routes instead.')

# Overview and dashboard

doc.add_page_break(); p('2  Dashboard and navigation',style='Heading 1')
p('Use the left navigation to move among the main views. Dashboard summarizes the selected machine; Machines lists the virtual equipment; Live Simulator focuses on operating controls; Telemetry shows generated records; Simulation Events shows recorded simulator actions and fault events.')

p('Dashboard areas',style='Heading 2')
bullet('Selected machine: displays the canonical machine ID, machine code, name, type, plant, shop floor, production line, and current simulator run state. Use its selector to switch the dashboard’s focus.')
bullet('Integration status: shows whether outbound push is disabled or ready, whether a receiver URL is configured, pending and failed counts, last attempt and success times, and the latest safe error. A secret key is never shown.')
bullet('Pipeline status: shows the simulator and raw SQLite storage. Outbound delivery is separately configured and disabled by default.')
bullet('Live sensor readings: current values, units, expected demo ranges, and a GOOD/abnormal status indicator. The displayed sensors depend on the machine.')
bullet('Telemetry trends: recent values plotted over time for the selected machine.')
bullet('Raw telemetry feed: locally stored records with time, reading ID, machine, sensor, value, expected range, status, quality, and fault mode. Use the text field to filter and the sort selector to reorder rows. Outbound queue status appears in Integration Status.')
p('Machines view',style='Heading 2')
p('The Machines page lists the 400 assets from machine-name.json with canonical identifiers, names, machine types, plants, shop floors, and production lines. Select a machine card to focus the simulator on that equipment. The master includes five-axis CNC, vertical, drilling and tapping, turning, horizontal, mill-turn, and grinding machine categories.')


# Controls

doc.add_page_break(); p('3  Operate the simulator',style='Heading 1')
p('Open Live Simulator from the left navigation, or scroll down the dashboard to Simulator controls. Select the machine first, then use the controls. Some screens may require scrolling because the raw telemetry table is long.')

p('Machine controls',style='Heading 2')
for lead,txt in [
('Start — ','begin continuous readings for the selected machine.'),('Pause / Resume — ','temporarily suspend generation, then continue it.'),('Stop — ','end continuous generation; existing records remain available.'),('Reset — ','return simulator state for that machine to its baseline.'),('Normal Mode — ','clear the active test fault/noise and return toward normal simulated operation.'),('Send data — ','generate and store an immediate reading batch without waiting for the next scheduled tick.')]: p(lead+txt,boldlead=lead)
p('Faults, noise, and speed',style='Heading 2')
p('Choose a fault in the Fault Scenario menu, then click Simulate Fault. Available simulated scenarios are Battery Overheating, Motor Vibration, Excessive Torque, Voltage Abnormality, Cooling Flow Low, Motor Temperature High, Machine Shutdown, and Sensor Failure. These retained fault modes affect sensor values over the simulation and do not represent real machine conditions.')
p('Noise Injection offers OFF, LOW (5%), MEDIUM (10%), and HIGH (20%). Noise can introduce data-quality issues such as missing readings, duplicates, invalid/extreme values, spikes, measurement variation, error markers, or older timestamps. The percentage is an injection setting, not a guaranteed percentage of rows with every possible issue.')
p('Simulation Speed offers 1x, 2x, 5x, and 10x. Higher settings generate faster simulated progression and can make the charts and record feed change more quickly.')
p('Demo scenarios',style='Heading 2')
p('A demo card chooses a canonical machine of the displayed FactoryPulse machine type and prepares a repeatable test setup. The demos cover Nominal operation, Temperature rise, Vibration, Cooling-flow fault, Noisy sensor, Fault + noise, and Full data pipeline. The full pipeline demo stages normal readings, then noise, then a fault, so the raw feed can show fault behavior and data-quality issues together. You can still use the controls during a demo.')

# Data and troubleshooting

doc.add_page_break(); p('4  Review data and understand the limits',style='Heading 1')
p('Telemetry view',style='Heading 2')
p('Inspect raw records in the Telemetry view or dashboard feed. Records include a unique reading ID, UTC timestamp, canonical machine ID and type, sensor identifiers, value and unit, expected demo range, machine status, quality label, and optional fault mode. API responses resolve the canonical display name from the machine ID. Noise may intentionally make values incomplete, inconsistent, duplicated, or out of chronological order. That is useful for exercising downstream data-cleaning workflows.')
p('Simulation Events view',style='Heading 2')
p('Use this view to review simulator events such as starts, stops, faults, noise changes, and demo progression. Events describe what the simulator did; they are not a downstream incident-management workflow.')
p('Important limits',style='Heading 2')
for x in ['This is a local demonstration simulator, not a controller for physical factory equipment. Do not connect it to machinery control systems.','Sensor ranges and generated faults are illustrative test values; they are not validated production limits or safety thresholds.','SQLite keeps local telemetry and an optional outbound delivery queue. Outbound delivery is disabled by default.','Machine learning, predictive-maintenance decisions, incident response, SOP/RAG guidance, and work orders belong to the future consuming platform, not this app.']: bullet(x)
p('Quick troubleshooting',style='Heading 2')
for lead,txt in [('Browser shows Not Found at port 8000 — ','the API server is alive, but the root URL has no page. Use http://127.0.0.1:5173 for the app or http://127.0.0.1:8000/docs for API docs.'),('Windows socket permission error — ','a port may be occupied or blocked. Check that no other service is using port 8000, then retry the backend command. Do not start a second copy on the same port.'),('Frontend cannot connect — ','confirm the backend terminal says startup complete, then refresh the frontend at port 5173.'),('Vite command not recognized — ','run it from the frontend directory and confirm frontend/node_modules exists; install the frontend dependencies if needed.')]: p(lead+txt,boldlead=lead)
p('API reference',style='Heading 2')
p('The REST API uses the /api/v1 prefix. Its interactive reference is available at http://127.0.0.1:8000/docs while the backend is running. Routes include /health, /integration/status, /machines, /telemetry, /telemetry/latest/{machine_id}, /telemetry/history/{machine_id}, simulation controls, and /simulation/events. Latest/history queries accept bounded limits; history supports from_timestamp and to_timestamp filters.')
p('Optional outbound delivery',style='Heading 2')
p('Delivery uses a SQLite outbox and a background worker. Local storage continues if a receiver is unavailable. Transient network errors, timeouts, HTTP 408/425/429, and server errors receive bounded retries; other HTTP errors are reported as failed. A reading is marked delivered only after a 2xx response. The queue deduplicates by reading_id; exactly-once behavior across a process crash also requires receiver-side idempotency.')
p('Do not enable delivery until FactoryPulse provides its actual receiver URL, accepted payload schema, authentication header requirements, and success/error response behavior. Configure these on the backend only: TELEMETRY_PUSH_ENABLED, TELEMETRY_RECEIVER_URL, TELEMETRY_AUTH_HEADER, TELEMETRY_API_KEY, TELEMETRY_CONNECT_TIMEOUT, and TELEMETRY_MAX_RETRIES. Keep the push switch false until the contract has been tested. The simulator API key is separate from receiver authentication. See the project README and .env.example for configuration details.')
p('Tests',style='Heading 2')
p(r'Run backend tests from the repository root with backend\.venv\Scripts\python.exe -m unittest discover -s tests. Run the frontend production build from frontend with npm run build. Tests use temporary SQLite databases and mock outbound HTTP; they do not require a live FactoryPulse service.')

# Core properties / metadata
props=doc.core_properties; props.title='FactoryPulse Simulator User Manual'; props.subject='Operator guide for local machine and IoT simulation'; props.author='OpenAI'
doc.save(OUT)
print(OUT)
