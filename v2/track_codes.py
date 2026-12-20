"""MK8DX course names and artwork URLs for restricted chat."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Track:
    code: str
    name: str
    icon_url: str


# Abbreviations: https://mariokartplayers.com/mk8dx/courselist.php?system=Switch-150cc
# Course display names: https://mariokart8.nintendo.com/ and
# https://mariokart8.nintendo.com/booster-course-pass/
# Nintendo course-select icons: https://www.mariowiki.com/Gallery:Mario_Kart_8_Deluxe
_COURSE_ART = 'https://mario.wiki.gallery/images/'
_COURSES = (
    # Mushroom Cup
    ("MKS", "Mario Kart Stadium", "5/50/MK8D_Mario_Kart_Stadium_Course_Icon_Full.png"),
    ("WP", "Water Park", "7/7d/MK8D_Water_Park_Course_Icon_Full.png"),
    ("SSC", "Sweet Sweet Canyon", "a/af/MK8D_Sweet_Sweet_Canyon_Course_Icon_Full.png"),
    ("TR", "Thwomp Ruins", "8/8b/MK8D_Thwomp_Ruins_Course_Icon_Full.png"),
    # Flower Cup
    ("MC", "Mario Circuit", "8/8e/MK8D_Mario_Circuit_Course_Icon_Full.png"),
    ("TH", "Toad Harbor", "5/55/MK8D_Toad_Harbor_Course_Icon_Full.png"),
    ("TM", "Twisted Mansion", "0/03/MK8D_Twisted_Mansion_Course_Icon_Full.png"),
    ("SGF", "Shy Guy Falls", "0/0a/MK8D_Shy_Guy_Falls_Course_Icon_Full.png"),
    # Star Cup
    ("SA", "Sunshine Airport", "5/52/MK8D_Sunshine_Airport_Course_Icon_Full.png"),
    ("DS", "Dolphin Shoals", "0/0e/MK8D_Dolphin_Shoals_Course_Icon_Full.png"),
    ("ED", "Electrodrome", "5/54/MK8D_Electrodrome_Course_Icon_Full.png"),
    ("MW", "Mount Wario", "4/49/MK8D_Mount_Wario_Course_Icon_Full.png"),
    # Special Cup
    ("CC", "Cloudtop Cruise", "3/3c/MK8D_Cloudtop_Cruise_Course_Icon_Full.png"),
    ("BDD", "Bone-Dry Dunes", "7/76/MK8D_Bone-Dry_Dunes_Course_Icon_Full.png"),
    ("BC", "Bowser's Castle", "7/76/MK8D_Bowser%27s_Castle_Course_Icon_Full.png"),
    ("RR", "Rainbow Road", "2/2e/MK8D_Rainbow_Road_Course_Icon_Full.png"),
    # Shell Cup
    ("rMMM", "Wii Moo Moo Meadows", "5/5b/MK8D_Wii_Moo_Moo_Meadows_Course_Icon_Full.png"),
    ("rMC", "GBA Mario Circuit", "a/a6/MK8D_GBA_Mario_Circuit_Course_Icon_Full.png"),
    ("rCCB", "DS Cheep Cheep Beach", "b/b8/MK8D_DS_Cheep_Cheep_Beach_Course_Icon_Full.png"),
    ("rTT", "N64 Toad's Turnpike", "7/72/MK8D_N64_Toad%27s_Turnpike_Course_Icon_Full.png"),
    # Banana Cup
    ("rDDD", "GCN Dry Dry Desert", "3/31/MK8D_GCN_Dry_Dry_Desert_Course_Icon_Full.png"),
    ("rDP3", "SNES Donut Plains 3", "3/32/MK8D_SNES_Donut_Plains_3_Course_Icon_Full.png"),
    ("rRRy", "N64 Royal Raceway", "5/50/MK8D_N64_Royal_Raceway_Course_Icon_Full.png"),
    ("rDKJ", "3DS DK Jungle", "b/bc/MK8D_3DS_DK_Jungle_Course_Icon_Full.png"),
    # Leaf Cup
    ("rWS", "DS Wario Stadium", "d/d2/MK8D_DS_Wario_Stadium_Course_Icon_Full.png"),
    ("rSL", "GCN Sherbet Land", "6/60/MK8D_GCN_Sherbet_Land_Course_Icon_Full.png"),
    ("rMP", "3DS Music Park", "a/ad/MK8D_3DS_Music_Park_Course_Icon_Full.png"),
    ("rYV", "N64 Yoshi Valley", "7/7e/MK8D_N64_Yoshi_Valley_Course_Icon_Full.png"),
    # Lightning Cup
    ("rTTC", "DS Tick-Tock Clock", "e/e1/MK8D_DS_Tick-Tock_Clock_Course_Icon_Full.png"),
    ("rPPS", "3DS Piranha Plant Slide", "f/f5/MK8D_3DS_Piranha_Plant_Slide_Course_Icon_Full.png"),
    ("rGV", "Wii Grumble Volcano", "0/02/MK8D_Wii_Grumble_Volcano_Course_Icon_Full.png"),
    ("rRRd", "N64 Rainbow Road", "3/31/MK8D_N64_Rainbow_Road_Course_Icon_Full.png"),
    # Egg Cup
    ("dYC", "GCN Yoshi Circuit", "0/09/MK8D_GCN_Yoshi_Circuit_Course_Icon_Full.png"),
    ("dEA", "Excitebike Arena", "4/44/MK8D_Excitebike_Arena_Course_Icon_Full.png"),
    ("dDD", "Dragon Driftway", "b/bf/MK8D_Dragon_Driftway_Course_Icon_Full.png"),
    ("dMC", "Mute City", "9/96/MK8D_Mute_City_Course_Icon_Full.png"),
    # Triforce Cup
    ("dWGM", "Wii Wario's Gold Mine", "b/b6/MK8D_Wii_Wario%27s_Gold_Mine_Course_Icon_Full.png"),
    ("dRR", "SNES Rainbow Road", "f/fa/MK8D_SNES_Rainbow_Road_Course_Icon_Full.png"),
    ("dIIO", "Ice Ice Outpost", "7/7a/MK8D_Ice_Ice_Outpost_Course_Icon_Full.png"),
    ("dHC", "Hyrule Circuit", "f/f9/MK8D_Hyrule_Circuit_Course_Icon_Full.png"),
    # Crossing Cup
    ("dBP", "GCN Baby Park", "9/95/MK8D_GCN_Baby_Park_Course_Icon_Full.png"),
    ("dCL", "GBA Cheese Land", "7/78/MK8D_GBA_Cheese_Land_Course_Icon_Full.png"),
    ("dWW", "Wild Woods", "2/25/MK8D_Wild_Woods_Course_Icon_Full.png"),
    ("dAC", "Animal Crossing", "c/cb/MK8D_Animal_Crossing_Course_Icon_Full.png"),
    # Bell Cup
    ("dNBC", "3DS Neo Bowser City", "9/91/MK8D_3DS_Neo_Bowser_City_Course_Icon_Full.png"),
    ("dRiR", "GBA Ribbon Road", "b/b1/MK8D_GBA_Ribbon_Road_Course_Icon_Full.png"),
    ("dSBS", "Super Bell Subway", "6/65/MK8D_Super_Bell_Subway_Course_Icon_Full.png"),
    ("dBB", "Big Blue", "0/0c/MK8D_Big_Blue_Course_Icon_Full.png"),
    # Golden Dash Cup
    ("bPP", "Tour Paris Promenade", "b/be/MK8D_Tour_Paris_Promenade_Course_Icon_Full.png"),
    ("bTC", "3DS Toad Circuit", "f/f6/MK8D_3DS_Toad_Circuit_Course_Icon_Full.png"),
    ("bCMo", "N64 Choco Mountain", "0/06/MK8D_N64_Choco_Mountain_Course_Icon_Full.png"),
    ("bCMa", "Wii Coconut Mall", "1/1b/MK8D_Wii_Coconut_Mall_Course_Icon_Full.png"),
    # Lucky Cat Cup
    ("bTB", "Tour Tokyo Blur", "2/27/MK8D_Tour_Tokyo_Blur_Course_Icon_Full.png"),
    ("bSR", "DS Shroom Ridge", "2/28/MK8D_DS_Shroom_Ridge_Course_Icon_Full.png"),
    ("bSG", "GBA Sky Garden", "1/19/MK8D_GBA_Sky_Garden_Course_Icon_Full.png"),
    ("bNH", "Ninja Hideaway", "3/36/MK8D_Ninja_Hideaway_Course_Icon_Full.png"),
    # Turnip Cup
    ("bNYM", "Tour New York Minute", "b/b1/MK8D_Tour_New_York_Minute_Course_Icon_Full.png"),
    ("bMC3", "SNES Mario Circuit 3", "d/de/MK8D_SNES_Mario_Circuit_3_Course_Icon_Full.png"),
    ("bKD", "N64 Kalimari Desert", "0/00/MK8D_N64_Kalimari_Desert_Course_Icon_Full.png"),
    ("bWP", "DS Waluigi Pinball", "0/09/MK8D_DS_Waluigi_Pinball_Course_Icon_Full.png"),
    # Propeller Cup
    ("bSS", "Tour Sydney Sprint", "6/62/MK8D_Tour_Sydney_Sprint_Course_Icon_Full.png"),
    ("bSL", "GBA Snow Land", "6/67/MK8D_GBA_Snow_Land_Course_Icon_Full.png"),
    ("bMG", "Wii Mushroom Gorge", "8/8d/MK8D_Wii_Mushroom_Gorge_Course_Icon_Full.png"),
    ("bSHS", "Sky-High Sundae", "6/69/MK8D_Sky-High_Sundae_Course_Icon_Full.png"),
    # Rock Cup
    ("bLL", "Tour London Loop", "9/94/MK8D_Tour_London_Loop_Course_Icon_Full.png"),
    ("bBL", "GBA Boo Lake", "f/f2/MK8D_GBA_Boo_Lake_Course_Icon_Full.png"),
    ("bRRM", "3DS Rock Rock Mountain", "4/46/MK8D_3DS_Rock_Rock_Mountain_Course_Icon_Full.png"),
    ("bMT", "Wii Maple Treeway", "e/e5/MK8D_Wii_Maple_Treeway_Course_Icon_Full.png"),
    # Moon Cup
    ("bBB", "Tour Berlin Byways", "9/94/MK8D_Tour_Berlin_Byways_Course_Icon_Full.png"),
    ("bPG", "DS Peach Gardens", "b/b9/MK8D_DS_Peach_Gardens_Course_Icon_Full.png"),
    ("bMM", "Merry Mountain", "e/e3/MK8D_Merry_Mountain_Course_Icon_Full.png"),
    ("bRR7", "3DS Rainbow Road", "4/48/MK8D_3DS_Rainbow_Road_Course_Icon_Full.png"),
    # Fruit Cup
    ("bAD", "Tour Amsterdam Drift", "f/fa/MK8D_Tour_Amsterdam_Drift_Course_Icon_Full.png"),
    ("bRP", "GBA Riverside Park", "4/4a/MK8D_GBA_Riverside_Park_Course_Icon_Full.png"),
    ("bDKS", "Wii DK Summit", "c/c4/MK8D_Wii_DK_Summit_Course_Icon_Full.png"),
    ("bYI", "Yoshi's Island", "8/8a/MK8D_Yoshi%27s_Island_Course_Icon_Full.png"),
    # Boomerang Cup
    ("bBR", "Tour Bangkok Rush", "3/3d/MK8D_Tour_Bangkok_Rush_Course_Icon_Full.png"),
    ("bMC", "DS Mario Circuit", "2/27/MK8D_DS_Mario_Circuit_Course_Icon_Full.png"),
    ("bWS", "GCN Waluigi Stadium", "a/aa/MK8D_GCN_Waluigi_Stadium_Course_Icon_Full.png"),
    ("bSSy", "Tour Singapore Speedway", "5/5a/MK8D_Tour_Singapore_Speedway_Course_Icon_Full.png"),
    # Feather Cup
    ("bAtD", "Tour Athens Dash", "c/ce/MK8D_Tour_Athens_Dash_Course_Icon_Full.png"),
    ("bDC", "GCN Daisy Cruiser", "d/d6/MK8D_GCN_Daisy_Cruiser_Course_Icon_Full.png"),
    ("bMH", "Wii Moonview Highway", "3/3d/MK8D_Wii_Moonview_Highway_Course_Icon_Full.png"),
    ("bSCS", "Squeaky Clean Sprint", "1/14/MK8D_Squeaky_Clean_Sprint_Course_Icon_Full.png"),
    # Cherry Cup
    ("bLAL", "Tour Los Angeles Laps", "8/8f/MK8D_Tour_Los_Angeles_Laps_Course_Icon_Full.png"),
    ("bSW", "GBA Sunset Wilds", "c/cf/MK8D_GBA_Sunset_Wilds_Course_Icon_Full.png"),
    ("bKC", "Wii Koopa Cape", "f/f2/MK8D_Wii_Koopa_Cape_Course_Icon_Full.png"),
    ("bVV", "Tour Vancouver Velocity", "4/4e/MK8D_Tour_Vancouver_Velocity_Course_Icon_Full.png"),
    # Acorn Cup
    ("bRA", "Tour Rome Avanti", "3/32/MK8D_Tour_Rome_Avanti_Course_Icon_Full.png"),
    ("bDKM", "GCN DK Mountain", "5/52/MK8D_GCN_DK_Mountain_Course_Icon_Full.png"),
    ("bDCt", "Wii Daisy Circuit", "6/62/MK8D_Wii_Daisy_Circuit_Course_Icon_Full.png"),
    ("bPPC", "Piranha Plant Cove", "a/ab/MK8D_Piranha_Plant_Cove_Course_Icon_Full.png"),
    # Spiny Cup
    ("bMD", "Tour Madrid Drive", "5/5c/MK8D_Tour_Madrid_Drive_Course_Icon_Full.png"),
    ("bRIW", "3DS Rosalina's Ice World", "e/ef/MK8D_3DS_Rosalina%27s_Ice_World_Course_Icon_Full.png"),
    ("bBC3", "SNES Bowser Castle 3", "3/36/MK8D_SNES_Bowser_Castle_3_Course_Icon_Full.png"),
    ("bRRw", "Wii Rainbow Road", "2/2a/MK8D_Wii_Rainbow_Road_Course_Icon_Full.png"),
)

TRACK_CODES = tuple(code for code, _, _ in _COURSES)
TRACKS_BY_CODE = {code.lower(): Track(code, name, _COURSE_ART + path)
                  for code, name, path in _COURSES}
TRACK_ALIASES = {'brr': 'brr7'}
