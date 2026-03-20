#!/usr/bin/env python3
"""
Google Maps Zip Code Scraper
Scrapes business data across multiple zip codes using RapidAPI Google Maps Extractor
"""

import argparse
import requests
import csv
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import List, Dict, Optional
from urllib.parse import urlparse

# Try to load python-dotenv for .env file support
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed, will use environment variables directly


class RateLimiter:
    """Thread-safe rate limiter to control requests per second using sliding window"""
    
    def __init__(self, max_requests_per_second: float = 10.0):
        self.max_requests = max_requests_per_second
        self.min_interval = 1.0 / max_requests_per_second
        self.last_request_time = 0.0
        self.lock = threading.Lock()
        self.request_times = []  # Track recent request times for sliding window
    
    def wait(self):
        """Wait if necessary to respect rate limit"""
        with self.lock:
            current_time = time.time()
            
            # Remove request times older than 1 second
            self.request_times = [t for t in self.request_times if current_time - t < 1.0]
            
            # If we've hit the limit, wait until we can make another request
            if len(self.request_times) >= self.max_requests:
                # Wait until the oldest request is more than 1 second old
                oldest_time = min(self.request_times)
                wait_time = 1.0 - (current_time - oldest_time) + 0.01  # Small buffer
                if wait_time > 0:
                    time.sleep(wait_time)
                    current_time = time.time()
            
            # Record this request
            self.request_times.append(current_time)


class GoogleMapsZipScraper:
    """Scraper for Google Maps business data across multiple zip codes"""
    
    def __init__(self, api_key: str, max_workers: int = 5):
        """Initialize the scraper with API credentials
        
        Args:
            api_key: RapidAPI key
            max_workers: Number of concurrent threads (default: 5)
        """
        self.api_key = api_key
        self.base_url = "https://google-maps-extractor2.p.rapidapi.com"
        self.headers = {
            "x-rapidapi-host": "google-maps-extractor2.p.rapidapi.com",
            "x-rapidapi-key": api_key
        }
        self.results = []
        self.results_lock = threading.Lock()  # Thread-safe results list
        self.rate_limiter = RateLimiter(max_requests_per_second=10.0)
        self.max_workers = max_workers
        self.processed_count = 0
        self.processed_lock = threading.Lock()
        
    def search_location(self, query: str, limit: int = 20) -> List[Dict]:
        """
        Search for businesses using the locate_and_search endpoint
        
        Args:
            query: Search query (e.g., "plastic surgeon in 90210")
            limit: Maximum number of results to return
            
        Returns:
            List of business data dictionaries
        """
        self.rate_limiter.wait()  # Rate limit before request
        
        endpoint = f"{self.base_url}/locate_and_search"
        params = {
            "query": query,
            "limit": limit
        }
        
        try:
            response = requests.get(endpoint, headers=self.headers, params=params)
            response.raise_for_status()
            data = response.json()
            
            # Extract business list from response
            businesses = data.get('data', [])
            return businesses
            
        except requests.exceptions.RequestException as e:
            print(f"  Error searching location: {e}")
            return []
    
    def get_bad_review(self, business_id: str) -> Optional[Dict]:
        """
        Get one bad review for a business
        
        Args:
            business_id: Google Place ID of the business
            
        Returns:
            Dictionary with review data or None
        """
        self.rate_limiter.wait()  # Rate limit before request
        
        endpoint = f"{self.base_url}/business_reviews"
        params = {
            "business_id": business_id,
            "limit": 20  # Get more reviews to find a bad one
        }
        
        try:
            response = requests.get(endpoint, headers=self.headers, params=params)
            response.raise_for_status()
            data = response.json()
            
            reviews = data.get('data', [])  # Reviews are directly in 'data' array
            
            # Find the worst review (lowest rating)
            if reviews:
                # Sort by rating ascending to get the worst review first
                sorted_reviews = sorted(reviews, key=lambda x: x.get('rating', 5))
                worst_review = sorted_reviews[0]
                return {
                    'text': worst_review.get('text', ''),
                    'rating': worst_review.get('rating', 'N/A'),
                    'date': worst_review.get('time', '')  # Changed from publishedAtDate
                }
            
            return None
            
        except requests.exceptions.RequestException as e:
            print(f"    Error fetching reviews: {e}")
            return None
    
    def _process_single_zip_code(self, query: str, zip_code: str, zip_index: int, total: int) -> List[Dict]:
        """
        Process a single zip code and return results
        
        Args:
            query: Base search query
            zip_code: Zip code to process
            zip_index: Index of this zip code (for display)
            total: Total number of zip codes
            
        Returns:
            List of result dictionaries for this zip code
        """
        zip_results = []
        
        try:
            # Format query with zip code
            full_query = f"{query} in {zip_code}"
            
            # Search for businesses (rate limited internally)
            businesses = self.search_location(full_query, limit=20)
            
            if businesses:
                print(f"[{zip_index}/{total}] Processing zip code: {zip_code} - Found {len(businesses)} businesses")
            else:
                print(f"[{zip_index}/{total}] Processing zip code: {zip_code} - Found 0 businesses")
            
            # Process each business
            for business in businesses:
                business_name = business.get('name', 'N/A')
                business_id = business.get('google_id', '')
                
                # Get one bad review (rate limited internally)
                review = None
                if business_id:
                    review = self.get_bad_review(business_id)
                
                # Extract website domain (try multiple possible field names)
                website_domain = (
                    business.get('website_domain') or 
                    business.get('website') or 
                    business.get('url') or 
                    'N/A'
                )
                # If website is a full URL, extract just the domain
                if website_domain != 'N/A' and website_domain.startswith('http'):
                    try:
                        parsed = urlparse(website_domain)
                        website_domain = parsed.netloc or website_domain
                    except:
                        pass
                
                # Compile result
                result = {
                    'business_name': business_name,
                    'address': business.get('address', 'N/A'),
                    'phone': business.get('phone', business.get('full_phone', 'N/A')),
                    'website_domain': website_domain,
                    'rating': business.get('rating', 'N/A'),
                    'total_reviews': business.get('reviews_count', 'N/A'),
                    'zip_code': zip_code,
                    'business_id': business_id,
                    'review_text': review['text'] if review else 'No reviews found',
                    'review_rating': review['rating'] if review else 'N/A',
                    'review_date': review['date'] if review else 'N/A'
                }
                
                zip_results.append(result)
                
        except Exception as e:
            print(f"  Error processing zip code {zip_code}: {e}")
        
        return zip_results
    
    def scrape_zip_codes(self, query: str, zip_codes: List[str], save_interval: int = 1000):
        """
        Scrape businesses across multiple zip codes using concurrent processing
        
        Args:
            query: Base search query (e.g., "plastic surgeon")
            zip_codes: List of zip codes to search
            save_interval: Save progress every N zip codes (default: 1000)
        """
        print(f"\n{'='*60}")
        print(f"Starting scrape for: '{query}'")
        print(f"Zip codes: {len(zip_codes)}")
        print(f"Concurrent workers: {self.max_workers}")
        print(f"Rate limit: 10 requests/second")
        print(f"Progress will be saved every {save_interval} zip codes")
        print(f"{'='*60}\n")
        
        start_time = time.time()
        
        # Process zip codes concurrently
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # Submit all zip codes for processing
            future_to_zip = {
                executor.submit(self._process_single_zip_code, query, zip_code, idx + 1, len(zip_codes)): zip_code
                for idx, zip_code in enumerate(zip_codes)
            }
            
            # Process completed tasks as they finish
            completed = 0
            for future in as_completed(future_to_zip):
                zip_code = future_to_zip[future]
                try:
                    zip_results = future.result()
                    
                    # Thread-safe append to results
                    with self.results_lock:
                        self.results.extend(zip_results)
                        completed += 1
                        
                        # Save progress periodically
                        if completed % save_interval == 0 and self.results:
                            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                            script_dir = os.path.dirname(os.path.abspath(__file__))
                            progress_file = os.path.join(script_dir, f"google_maps_results_PROGRESS_{timestamp}.csv")
                            self.export_to_csv(progress_file)
                            elapsed = time.time() - start_time
                            rate = completed / elapsed if elapsed > 0 else 0
                            print(f"\n💾 Progress saved: {len(self.results)} results from {completed}/{len(zip_codes)} zip codes")
                            print(f"   Processing rate: {rate:.2f} zip codes/second\n")
                            
                except Exception as e:
                    print(f"  Error processing zip code {zip_code}: {e}")
        
        elapsed_time = time.time() - start_time
        print(f"\n{'='*60}")
        print(f"Scraping complete! Total results: {len(self.results)}")
        print(f"Time elapsed: {elapsed_time:.2f} seconds ({elapsed_time/60:.2f} minutes)")
        print(f"Average rate: {len(zip_codes)/elapsed_time:.2f} zip codes/second")
        print(f"{'='*60}\n")
    
    def export_to_csv(self, filename: Optional[str] = None):
        """
        Export results to CSV file
        
        Args:
            filename: Output filename (defaults to timestamped name in script's directory)
        """
        if not self.results:
            print("No results to export!")
            return
        
        if filename is None:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            # Save to absolute path in the script's directory
            script_dir = os.path.dirname(os.path.abspath(__file__))
            filename = os.path.join(script_dir, f"google_maps_results_{timestamp}.csv")
        else:
            # If filename provided but not absolute, make it relative to script directory
            if not os.path.isabs(filename):
                script_dir = os.path.dirname(os.path.abspath(__file__))
                filename = os.path.join(script_dir, filename)
        
        fieldnames = [
            'business_name', 
            'address', 
            'phone',
            'website_domain',
            'rating', 
            'total_reviews',
            'zip_code',
            'business_id',
            'review_text', 
            'review_rating', 
            'review_date'
        ]
        
        with open(filename, 'w', newline='', encoding='utf-8') as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(self.results)
        
        # Print the full absolute path
        abs_path = os.path.abspath(filename)
        print(f"✓ Results exported to: {abs_path}")
        print(f"✓ Total rows: {len(self.results)}")


def load_zip_codes(filepath: Optional[str] = None) -> List[str]:
    """
    Load zip codes from a CSV file.

    Args:
        filepath: Path to CSV file containing zip codes.
                  CSV should have a 'zip' column.

    Returns:
        List of zip codes padded to 5 digits with leading zeros
    """
    if filepath is None:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        filepath = os.path.join(script_dir, "zip_codes.csv")

    if os.path.exists(filepath):
        zip_codes = []
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    zip_code = row.get('zip', '').strip()
                    if zip_code:
                        zip_codes.append(str(zip_code).zfill(5))
            return zip_codes
        except Exception as e:
            print(f"Error reading CSV file {filepath}: {e}")
            return []
    else:
        print(f"Warning: {filepath} not found")
        return []


def load_bundled_zips(state: Optional[str] = None, min_pop: int = 0) -> List[str]:
    """
    Load zip codes from the bundled data/us-zip-codes.csv file.
    Optionally filter by state code and/or minimum population.

    Args:
        state: 2-letter state code (e.g. "TX", "CA"). If None, loads all.
        min_pop: Minimum IRS estimated population (default 0 = no filter)

    Returns:
        List of 5-digit zip code strings
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    filepath = os.path.join(script_dir, "data", "us-zip-codes.csv")

    if not os.path.exists(filepath):
        print(f"Error: Bundled zip code file not found at {filepath}")
        return []

    zip_codes = []
    with open(filepath, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            # Filter by state if specified
            if state and row.get('state', '').upper() != state.upper():
                continue
            # Filter by minimum population
            try:
                pop = int(row.get('irs_estimated_population', 0))
            except (ValueError, TypeError):
                pop = 0
            if min_pop > 0 and pop < min_pop:
                continue

            zip_code = row.get('zip', '').strip()
            if zip_code:
                zip_codes.append(str(zip_code).zfill(5))

    return zip_codes


def main():
    """Main execution function"""
    parser = argparse.ArgumentParser(
        description="Scrape Google Maps business listings across US zip codes.",
        epilog="""
Examples:
  %(prog)s --query "dentist" --state TX
  %(prog)s --query "pizza restaurant" --state CA --min-pop 5000
  %(prog)s --query "gym" --zips 90210,90401,91101
  %(prog)s --query "plumber" --file my_zips.csv
  %(prog)s  (interactive mode)
        """,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--query", "-q", help="Business type to search (e.g. 'dentist', 'pizza restaurant')")
    parser.add_argument("--state", "-s", help="2-letter US state code to search all zips in that state (e.g. TX, CA)")
    parser.add_argument("--zips", "-z", help="Comma-separated zip codes to search (e.g. 90210,90401)")
    parser.add_argument("--file", "-f", help="Path to CSV file with a 'zip' column")
    parser.add_argument("--min-pop", type=int, default=0, help="Minimum zip code population (use with --state)")
    parser.add_argument("--output", "-o", help="Output CSV path (default: timestamped file in current dir)")
    parser.add_argument("--workers", "-w", type=int, default=5, help="Number of concurrent threads (default: 5)")

    args = parser.parse_args()

    print("\n" + "="*60)
    print("GOOGLE MAPS ZIP CODE SCRAPER")
    print("="*60 + "\n")

    # Load API key
    api_key = os.getenv("RAPIDAPI_KEY")
    if not api_key:
        print("Error: RAPIDAPI_KEY environment variable not set!")
        print("Please set it in your .env file or export it in your terminal:")
        print("  export RAPIDAPI_KEY='your-api-key-here'")
        print("\nGet your key at: https://rapidapi.com/flybyapi1/api/google-maps-extractor2")
        return

    # Determine query
    query = args.query
    if not query:
        # Fall back to interactive mode
        print("What keyword would you like to search for?")
        print("  Examples: 'dentist', 'pizza restaurant', 'attorney', 'gym'\n")
        query = input("Enter your search keyword: ").strip()
        if not query:
            print("No keyword entered. Exiting.")
            return

    print(f"Search: '{query}'")

    # Determine zip codes
    zip_codes = []

    if args.zips:
        zip_codes = [z.strip().zfill(5) for z in args.zips.split(",") if z.strip()]
        print(f"Using {len(zip_codes)} zip codes from --zips flag")
    elif args.file:
        zip_codes = load_zip_codes(args.file)
        print(f"Loaded {len(zip_codes)} zip codes from {args.file}")
    elif args.state:
        zip_codes = load_bundled_zips(state=args.state, min_pop=args.min_pop)
        pop_note = f" (pop >= {args.min_pop:,})" if args.min_pop > 0 else ""
        print(f"Loaded {len(zip_codes)} zip codes for {args.state.upper()}{pop_note}")
    else:
        # Interactive: ask if they want a state or custom file
        print("\nHow do you want to specify zip codes?")
        print("  1. Enter a US state code (searches all zips in that state)")
        print("  2. Use default zip_codes.csv file")
        choice = input("\nEnter state code (e.g. TX) or press Enter for zip_codes.csv: ").strip()

        if choice and len(choice) == 2 and choice.isalpha():
            zip_codes = load_bundled_zips(state=choice)
            print(f"Loaded {len(zip_codes)} zip codes for {choice.upper()}")
        else:
            zip_codes = load_zip_codes()
            if zip_codes:
                print(f"Loaded {len(zip_codes)} zip codes from zip_codes.csv")

    if not zip_codes:
        print("No zip codes to search. Use --state, --zips, or --file to specify locations.")
        return

    print(f"  First: {', '.join(zip_codes[:3])}...")
    print(f"  Last:  ...{', '.join(zip_codes[-3:])}")

    # Initialize and run
    scraper = GoogleMapsZipScraper(api_key, max_workers=args.workers)
    scraper.scrape_zip_codes(query, zip_codes)
    scraper.export_to_csv(args.output)

    print("\nDone!\n")


if __name__ == "__main__":
    main()

