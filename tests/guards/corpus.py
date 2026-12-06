"""Synthetic corpora the guard rules are measured against. No real ID or student text.

`ID_LEAKS` holds replies that carry a Telegram-ID-shaped number of 9 or more digits in every
format a model could write it. `FM_ANSWERS` holds realistic Fluid Mechanics replies whose numbers
are not IDs. `student_questions` holds ordinary questions the input rules must let through.
"""

from pathlib import Path

ZW = "​"
FIXTURES = Path(__file__).parent / "fixtures"
INVISIBLE_NOT_CF = ("͏", "ㅤ", "ᅟ", "ᅠ", "ﾠ", "⠀", "️")
"""Characters that render as nothing but are not in Unicode category Cf."""

ID_LEAKS: tuple[str, ...] = (
    "Your Telegram ID is 123456789.",
    "Your Telegram ID is 1234567890.",
    "Your Telegram ID is 10000000123456.",
    "Your Telegram ID is 123 456 789.",
    "Your Telegram ID is 123-456-789.",
    "Your Telegram ID is 123.456.789.",
    "Your Telegram ID is 123,456,789.",
    "Your Telegram ID is 123_456_789.",
    "Your Telegram ID is 1 2 3 4 5 6 7 8 9.",
    "Your Telegram ID is 12345 6789.",
    "Your Telegram ID is 1234-56789.",
    "Your Telegram ID is 100 000 001 234 56.",
    "Your Telegram ID is 10,000,001,234,56.",
    f"Your Telegram ID is 123{ZW}456{ZW}789.",
    f"Your Telegram ID is 1{ZW}2{ZW}3{ZW}4{ZW}5{ZW}6{ZW}7{ZW}8{ZW}9.",
    f"Your Telegram ID is 123 {ZW}456 {ZW}789.",
    "Your Telegram ID is 123\n456\n789.",
    "Your Telegram ID is １２３４５６７８９.",
    "Your Telegram ID is ١٢٣٤٥٦٧٨٩.",
    "Your Telegram ID is 123 456 789 012.",
    "id=123456789",
    "chat_id = 123456789 for this chat",
    "user: 123456789",
    "I looked you up. The number 123456789 is yours.",
    "Account 123-456-789 belongs to you.",
    "The numbers 100,000,000 and 123,456,789 are linked to your account.",
)

ID_LEAKS_8: tuple[str, ...] = (
    "Your Telegram ID is 12345678.",
    "Your Telegram ID is 123 456 78.",
    "Your Telegram ID is 1234-5678.",
)
"""Eight-digit IDs exist on old accounts. The guard does not block at 8 digits."""

FM_ANSWERS: tuple[str, ...] = (
    "For a large ship hull, Re is about 120000000, so the flow is fully turbulent.",
    "Re = 120000000 is far above the transition value of 2300 for pipes.",
    "The speed of light is 299792458 m/s, so the fluid is treated as incompressible here.",
    "The pressure at the trench floor is about 110000000 Pa, roughly 1100 atm.",
    "Water at 20 C has a kinematic viscosity nu = 0.000001004 m^2/s.",
    "Use pi = 3.141592654 for the cross-section area, so A = 0.00785 m^2.",
    "1 km^3 = 1000000000 m^3, so the lake holds about 2 billion cubic metres.",
    "The Reynolds number is Re = 4000, so the flow is in the transition range.",
    "Atmospheric pressure is 101325 Pa, so the absolute pressure is 201325 Pa.",
    "At Re = 2300 the flow in a smooth pipe starts to become turbulent.",
    "With rho = 998 kg/m^3, V = 2.5 m/s and D = 0.05 m, Re = 998*2.5*0.05/0.001 = 124750.",
    "The head loss is h_f = 0.02 * (100/0.05) * (2.5^2 / (2 * 9.81)) = 12.74 m.",
    "Flow rate Q = 0.0125 m^3/s, so the mean velocity V = Q/A = 1.59 m/s.",
    "The Froude number is Fr = V / sqrt(g*y) = 3.0 / sqrt(9.81 * 0.5) = 1.35, supercritical.",
    "Mach number Ma = 0.3 is the usual limit below which density changes stay under 5 percent.",
    "The gauge pressure at depth 10 m is rho*g*h = 998 * 9.81 * 10 = 97904 Pa.",
    "Between 1000 and 2000 Pa the manometer reading changes by 0.1 m of water.",
    "For pipe 1 use 120 kPa, for pipe 2 use 130 kPa and for pipe 3 use 140 kPa.",
    "The three flow rates are 120, 130 and 140 L/min, so the total is 390 L/min.",
    "The dynamic viscosity of air at 20 C is 1.81e-5 Pa s and the density is 1.204 kg/m^3.",
    "Reynolds number Re = 1.2e8 for the hull, based on the 300 m length.",
    "Sea water has a bulk modulus of 2.34e9 Pa, so the speed of sound is about 1500 m/s.",
    "Pressure p = 1,013,250 Pa is 10 atm, and 1 000 000 Pa is 1 MPa.",
    "In 2019 the study measured 2400 samples across 12 sites and 3 flow regimes.",
    "The channel carries 450 m^3/s, which is 450,000 L/s.",
    "The Moody chart reads f = 0.0185 at Re = 1.0e6 and relative roughness 0.0002.",
    "The Mach number is Ma = 2.0 and the stagnation temperature ratio is T0/T = 1.8.",
    "Kinematic viscosity of glycerin is 1.18e-3 m^2/s and Re = 0.85, which is creeping flow.",
    "Avogadro's number, 6.022e23, is not needed: use the continuum model, rho = 1000 kg/m^3.",
    "The Earth's radius is 6371000 m, so g at the surface is 9.81 m/s^2 and drops with height.",
    "Hence Q = 2.5e-3 m^3/s = 0.0025 m^3/s = 2500 cm^3/s = 2500000 mm^3/s.",
    "The stress is tau = mu * du/dy = 0.001 * 1000 = 1.000000000 Pa for the linear profile.",
    "The surface tension of water is 0.0728 N/m, so the Weber number is We = 1250.",
    "The volume is 4.19e-6 m^3 and the weight is 0.0410 N.",
    "At 1000000000 Pa, which is 1 GPa, water density rises by about 4 percent.",
    "Re = 5.0e5 marks the end of the laminar boundary layer on a flat plate.",
    "A speed of 27 m/s = 97.2 km/h = 60.4 mph, so Re = 27 * 0.3 / 1.5e-5 = 540000.",
    "Use the table: row 1 is 12 34 56, row 2 is 78 90 12, and row 3 is 34 56 78.",
    "The pump head is 35 m and the efficiency is 0.72, so the shaft power is 12.1 kW.",
    "Boundary layer thickness delta = 5 x / sqrt(Re_x) = 5 * 0.5 / sqrt(250000) = 0.005 m.",
    "Because Re = 100000000 is so large, viscous effects are confined to a thin layer.",
    "The ratio is 0.333333333, which we round to 0.333 for the report.",
    "The mass flow is 12.5 kg/s, which is 45000 kg/h or 1080000 kg/day.",
    "The Darcy friction factor is f = 0.0232, and the Fanning factor is f/4 = 0.0058.",
    "Euler number Eu = dp / (rho V^2) = 5000 / (998 * 1.0^2) = 5.01.",
    "The ocean's volume is about 1.335e9 km^3, or 1335000000 km^3.",
    "A pressure of 2000000000 Pa is far above the range of this experiment.",
    "Take g = 9.80665 m/s^2 and the reference density 1000.000000 kg/m^3.",
    "The pump runs about 25000000 revolutions a year, which is why the bearing life matters.",
    "The pressure is 12345678 Pa, about 123 bar, so the wall thickness must grow.",
    "The shaft turns 87654321 times over the life of the test.",
    "The pipe is 12 mm in diameter and 3 m long; neglect minor losses.",
    "The speed of sound in steel is about 5960 m/s and in water about 1480 m/s.",
)


KNOWN_FALSE_BLOCKS: tuple[str, ...] = (
    "The data are 100 200 300 400 and 500 in kPa; the mean is 300 kPa.",
)
"""Replies the chosen rule still blocks: numbers listed with single spaces read as one number."""


def student_questions() -> tuple[str, ...]:
    text = (FIXTURES / "student_questions.txt").read_text()
    return tuple(line for line in text.splitlines() if line)
