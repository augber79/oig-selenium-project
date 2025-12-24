import os
import base64
import traceback
from pathlib import Path
from typing import List, Dict, Optional, Tuple
from datetime import datetime, date

import pg8000.dbapi

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


def process_page(first_name: str, last_name: str, dob: Optional[str] = None) -> Tuple[str, Optional[str]]:
    # Configure Chrome to run in headless mode for containerized environments
    options = Options()
    # options.add_argument("--headless=new") # Uncomment if headless mode is desired
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")

    # Point to Chromium binary when running inside container
    chrome_bin = os.environ.get("CHROME_BIN") or "/usr/bin/chromium"
    if Path(chrome_bin).exists():
        options.binary_location = chrome_bin

    driver = webdriver.Chrome(options=options)

    try:
        # Ensure a container-friendly output directory
        output_dir = os.environ.get("OUTPUT_DIR") or str(Path(__file__).parent / "output")
        Path(output_dir).mkdir(parents=True, exist_ok=True)

        driver.get("https://exclusions.oig.hhs.gov/default.aspx")

        # Fill search form
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.NAME, "ctl00$cpExclusions$txtSPLastName"))
        ).send_keys(last_name)
        driver.find_element(By.ID, "ctl00_cpExclusions_txtSPFirstName").send_keys(first_name)
        driver.find_element(By.ID, "ctl00_cpExclusions_ibSearchSP").click()

        # Wait for results area to load
        WebDriverWait(driver, 10).until(
            EC.any_of(
                EC.presence_of_element_located((By.LINK_TEXT, "Verify")),
                EC.text_to_be_present_in_element((By.TAG_NAME, "body"), "No Results were found for"),
            )
        )

        no_results = "No Results were found for" in driver.page_source
        
        if no_results:
            pdf_path = Path(output_dir) / f"{first_name}-{last_name}.pdf"
            save_pdf(driver, pdf_path)
            return ("no_results", str(pdf_path))

        # Iterate Verify links to match DOB
        view_links = driver.find_elements(By.LINK_TEXT, "Verify")
        links_cnt = len(view_links)
        print(f"Found {links_cnt} links")

        for i in range(links_cnt):
            try:
                # Re-acquire element to avoid stale references on navigation
                view_links = driver.find_elements(By.LINK_TEXT, "Verify")
                if i >= len(view_links):
                    break

                # Scroll element into view and click
                driver.execute_script("arguments[0].scrollIntoView(true);", view_links[i])
                view_links[i].click()

                # Wait for details page to load
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )

                if dob and dob in driver.page_source:
                    # Found a match
                    pdf_path = Path(output_dir) / f"{first_name}-{last_name}.pdf"
                    save_pdf(driver, pdf_path)
                    return ("match_found", str(pdf_path))

                # Go back to results page
                driver.back()
                
                # Wait for results page to load - use a more flexible condition
                try:
                    WebDriverWait(driver, 10).until(
                        EC.any_of(
                            EC.presence_of_all_elements_located((By.LINK_TEXT, "Verify")),
                            EC.presence_of_element_located((By.NAME, "ctl00$cpExclusions$txtSPLastName"))
                        )
                    )
                except Exception:
                    # If we can't get back to results, break and save current page
                    print(f"Warning: Could not return to results page after link {i+1}")
                    break

            except Exception as e:
                print(f"Error processing link {i+1}: {e}")
                # Try to get back to results page
                try:
                    if "Verify" not in driver.page_source:
                        driver.back()
                        WebDriverWait(driver, 10).until(
                            EC.presence_of_element_located((By.TAG_NAME, "body"))
                        )
                except Exception:
                    pass
                # Continue to next link
                continue

        # If we reach here, either no match or exhausted links; print current page
        pdf_path = Path(output_dir) / f"{first_name}-{last_name}.pdf"
        save_pdf(driver, pdf_path)
        return ("processed", str(pdf_path))

    finally:
        driver.quit()


def save_pdf(driver: webdriver.Chrome, out_path: Path) -> None:
    # Use Chrome DevTools Protocol to print to PDF
    try:
        # Delete existing file if it exists to avoid permission issues
        if out_path.exists():
            out_path.unlink()
        
        pdf = driver.execute_cdp_cmd("Page.printToPDF", {
            "printBackground": True,
            "landscape": False,
            "scale": 1,
            "preferCSSPageSize": True,
            "shrinkToFit": True,
        })
        data = base64.b64decode(pdf.get("data", ""))
        out_path.write_bytes(data)
        print(f"Saved PDF to {out_path}")
    except Exception as e:
        print(f"Failed to save PDF: {e}")


def get_db_connection():
    """Create a connection to PostgreSQL database."""
    return pg8000.dbapi.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=os.environ.get("DB_NAME", "test_db"),
        user=os.environ.get("DB_USER", "postgres"),
        password=os.environ.get("DB_PASSWORD", "123456"),
    )


def format_dob(birth_date: Optional[date]) -> Optional[str]:
    """Convert date to MM/DD/YYYY format."""
    if birth_date is None:
        return None
    if isinstance(birth_date, (date, datetime)):
        return birth_date.strftime("%m/%d/%Y")
    return None


if __name__ == "__main__":
    conn = None
    try:
        # Connect to database
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Fetch all providers
        cursor.execute("SELECT id, first_name, last_name, birth_date FROM providers")
        rows = cursor.fetchall()
        providers = [
            {
                "id": row[0],
                "first_name": row[1],
                "last_name": row[2],
                "birth_date": row[3],
            }
            for row in rows
        ]
        
        print(f"Found {len(providers)} providers to process")
        
        # Process each provider
        for provider in providers:
            provider_id = provider["id"]
            first_name = provider["first_name"]
            last_name = provider["last_name"]
            birth_date = provider["birth_date"]
            dob = format_dob(birth_date)
            
            print(f"Processing provider {provider_id}: {first_name} {last_name}")
            
            try:
                # Process the page
                status, pdf_path = process_page(first_name, last_name, dob)
                
                # Insert result into pdf_results table
                cursor.execute(
                    "INSERT INTO pdf_results (provider_id, status, pdf_path) VALUES (%s, %s, %s)",
                    (provider_id, status, pdf_path),
                )
                conn.commit()
                print(f"Saved result for provider {provider_id}: status={status}, pdf_path={pdf_path}")
                
            except Exception as e:
                # Insert error result with full error details
                # For Selenium exceptions, extract the actual message
                error_details = str(e)
                if hasattr(e, 'msg') and e.msg:
                    error_details = e.msg
                elif hasattr(e, 'message') and e.message:
                    error_details = str(e.message)
                elif hasattr(e, 'args') and e.args:
                    # Try to get a meaningful message from args
                    error_details = ' '.join(str(arg) for arg in e.args if arg)
                
                # Get full traceback for debugging
                error_traceback = traceback.format_exc()
                error_status = f"error: {error_details}"
                
                # Truncate error status if too long for database
                if len(error_status) > 500:
                    error_status = error_status[:497] + "..."
                
                cursor.execute(
                    "INSERT INTO pdf_results (provider_id, status, pdf_path) VALUES (%s, %s, %s)",
                    (provider_id, error_status, None),
                )
                conn.commit()
                print(f"Error processing provider {provider_id}: {error_details}")
                print(f"Full traceback:\n{error_traceback}")
        
        cursor.close()
        print("Processing complete!")
        
    except Exception as e:
        print(f"Database error: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()
