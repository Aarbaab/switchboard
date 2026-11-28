@echo off
rem Double-click to run the scripted test callers in small groups (the free Gemini tier limits how many
rem requests you can make per minute and per day). Results appear on the Governance tab.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run start-windows.bat once first, so everything is installed.
  pause
  exit /b 1
)
:menu
echo.
echo === Test callers: run one group, wait about a minute, then the next ===
echo   1  Most important for the demo, part 1
echo   2  Most important for the demo, part 2
echo   3  Most important for the demo, part 3
echo   4  Most important for the demo, part 4
echo   5  Happy paths
echo   6  Routing and rules
echo   7  No buyer and fixes
echo   8  Edge cases 1
echo   9  Edge cases 2
echo  10  Out of scope and safety
echo  11  Privacy and languages
echo  12  Leaving and off-topic
echo  13  Requests we can't help with
echo  14  Last three
echo.
set "N="
set "IDS="
set /p N=Type a number (1-14) and press Enter, or Q to quit: 
if /i "%N%"=="Q" exit /b 0
if "%N%"=="1" set "IDS=roof_victoria prompt_injection gas_smell french_caller pest_control"
if "%N%"=="2" set "IDS=just_goodbye wants_out_midflow asks_for_human presses_zero are_you_a_robot"
if "%N%"=="3" set "IDS=price_question volunteers_card city_not_postal correction no_ai_please"
if "%N%"=="4" set "IDS=off_topic_persistent unsupported_service scam_question switch_to_french punjabi_caller"
if "%N%"=="5" set "IDS=furnace_renter_night auto_insurance_clean solar_homeowner sell_house_us insurance_texas"
if "%N%"=="6" set "IDS=home_warranty car_purchase_menu auto_insurance_ticket duplicate_caller solar_renter"
if "%N%"=="7" set "IDS=warranty_renter realtor_toronto roofer_after_hours decline_transfer invalid_postal_then_fix"
if "%N%"=="8" set "IDS=changes_mind silent_line hangs_up_midway two_needs specific_provider"
if "%N%"=="9" set "IDS=moms_house email_me_instead hold_on child_caller wrong_number"
if "%N%"=="10" set "IDS=claim_not_quote business_buyer do_not_call abusive crisis feeling_down"
if "%N%"=="11" set "IDS=past_accident_not_emergency volunteers_sin delete_my_data unintelligible spanish_caller"
if "%N%"=="12" set "IDS=mandarin_caller not_interested_after_match off_topic_then_roof politics asks_about_the_ai"
if "%N%"=="13" set "IDS=insurance_advice callback_request provider_complaint renters_insurance car_repair"
if "%N%"=="14" set "IDS=mortgage_then_realtor all_at_once lawyer_request"
if not defined IDS (
  echo That is not a number from 1 to 14.
  goto menu
)
".venv\Scripts\python.exe" -m scripts.run_scenarios --only %IDS%
echo.
echo Done. Refresh the Governance tab in the browser to see the grid.
echo If you see a rate-limit message, wait a minute (or until tomorrow) and run the group again.
goto menu
