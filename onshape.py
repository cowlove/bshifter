#!/usr/bin/python3 -u
import AutoWebDriver 
from selenium.webdriver.common.by import By
import time
import subprocess
from os import listdir
from os.path import isfile, join, expanduser
import re
import sys

# Headless by default, use --show to get a visible browser window
w = AutoWebDriver.AutoWebDriver(headless="--show" not in sys.argv)
if (w.exists('//a[@class="alert-link os-message-bubble-link"]')):
    w.click('//a[@class="alert-link os-message-bubble-link"]', 2)

# Always go back through the document list, so a browser left running from a previous
# run picks up the most recently opened document instead of staying on the old one
w.get("https://cad.onshape.com/signin")
w.waitPageLoaded()
time.sleep(2)
e = w.exists('//input[@placeholder="Email"]')
if e: 
    w.keys('//input[@placeholder="Email"]', "jim@vheavy.com")
    w.click('//button[@class="btn btn-primary continue-button"]')
    w.keys('//input[@placeholder="Password"]', "tlatla53OS")
    w.click('//button[text()="Sign in"]')
w.click('//img[@class="navbar-onshape-logo"]')
print("Most recent document: " + w.waitInteractable('(//div[@class="osx-last-opened-item ng-star-inserted"])[1]').text.replace("\n", " | "))
w.click('(//div[@class="osx-last-opened-item ng-star-inserted"])[1]') # First document in list

w.waitPageLoaded()
e = w.waitInteractable('(//span[contains(@class, "os-tab-name")])[1]')
partStudio = e.text
ver = 1
for f in listdir(expanduser("~/Downloads/")):
    m = re.match("N(\\d+) " + partStudio + ".stl", f)
    if (m):
        ver = max(ver, int(m.group(1)) + 1)
fname = expanduser("~/Downloads/N%04d %s.stl" % (ver, partStudio))
print("Downloading Part Studio '" +  partStudio + "' as file '" + fname + "'")


time.sleep(2)
w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
w.rclick('//element-name[@data-bs-original-title="' + partStudio + '"]')
w.click('//span[text()="Export…"]')	
w.click('//input[@id="export-filename-input"]')	
w.clear('//input[@id="export-filename-input"]')	
w.keys('//input[@id="export-filename-input"]', "N%04d %s"  % (ver, partStudio))
w.click('//button[text()="Export"]')

# Wait for download to complete.  Use stl_bbox to check for complete file             
# stl_bbox from git clone https://github.com/AllwineDesigns/stl_cmd.git
while True:
    print ("Checking on download file '" + fname + "'...")
    time.sleep(1)
    completedProc = subprocess.run(('stl_bbox', fname))
    if completedProc.returncode == 0:
        print("File '" + fname + "' complete, success!")
        break

#w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
#w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
#w.click('//element-name[@data-bs-original-title="' + partStudio + '"]')
        
