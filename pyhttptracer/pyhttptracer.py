#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import argparse
import datetime
import time
import functools
import types
import concurrent.futures
from os import path
from urllib.parse import urlsplit, urljoin, quote

import validators
import curl_cffi as requests
from bs4 import BeautifulSoup
from w3lib.url import safe_url_string

import pprint

# Globals
VERSION = '1.0'
OUTPUT_FILE = 'traced_redirects.txt'
DEVICE_DESKTOP = 'desktop'
DEVICE_MOBILE = 'mobile'
DEVICE_BOTH = 'desktop_and_mobile'

# Options definition
parser = argparse.ArgumentParser()

in_grp = parser.add_argument_group('Input parameters')
in_grp.add_argument('URL', help = 'Single URL target given as a positional argument', nargs='?')
in_grp.add_argument('-i', '--input-file', help="Input file")

out_grp = parser.add_argument_group('Output parameters')
out_grp.add_argument('-o', '--output-file', help='Output file (default "./%s")' % OUTPUT_FILE, default=path.abspath(path.join(os.getcwd(), './%s' % OUTPUT_FILE)))
out_grp.add_argument('-n', '--no-verbose', help='Do not display the chain (default "False")', default=False, action='store_true')

connect_grp = parser.add_argument_group('Connection parameters')
connect_grp.add_argument('-d', '--device', help='Device(s) to use: "%s", "%s", "%s" (default: "%s")' % (DEVICE_BOTH, DEVICE_DESKTOP, DEVICE_MOBILE, DEVICE_BOTH), choices=[DEVICE_BOTH, DEVICE_DESKTOP, DEVICE_MOBILE], default = DEVICE_BOTH)
connect_grp.add_argument('-p', '--proxy', help='Proxy configuration (e.g "-p \'http://127.0.0.1:8080\', use "socks5h" scheme to make the proxy resolve DNS requests")', type=str.lower, default = None)
connect_grp.add_argument('-w', '--max-workers', help="Number of parallel workers (default 10)", default = 10, type = int)

def set_proxies(options):
    res = None
    if options.proxy:
        res = { 'http': options.proxy,
                'https': options.proxy }
    return res

def find_meta_refresh(res, redirect_chain):
    result = False
    
    soup = BeautifulSoup(res.content, 'html.parser')
    meta_tag = soup.find('meta', attrs={'http-equiv': 'refresh'})
    if meta_tag:
        # Extract the content attribute of the meta tag
        meta_content = meta_tag.get('content', '')
        if meta_content:
            # Find the URL after the delay time (in the format "5;url=http://example.com")
            if 'url=' in meta_content:
                # Extract the URL part
                url_part = meta_content.split('url=')[-1]
                # Normalize the URL (handle relative URLs)
                normalized_url = urljoin(res.url, url_part)
                
                redirect_chain.append(("200 | meta_refresh", normalized_url))
                
                result = normalized_url
            else:
                print('[!] meta tag found, but no meta refresh url found')
        
    return result


def list_targets(options):
    targets = []
    
    if options.URL != None:
        if validators.url(options.URL):
            targets = [options.URL]
        else:
            print('[!] The provided value "%s" is not a valid URL' % options.URL)
    
    elif options.input_file != None:
        with open(options.input_file,  mode='r', encoding='utf-8') as fd_input:        
            for line in fd_input:
                line = line.strip()
                if line:
                    if line.startswith(('http://', 'https://')):
                        if validators.url(line):
                            entry = safe_url_string(line)
                            if validators.url(entry):
                                targets.append(entry)
                    else:
                        for scheme in ['http://', 'https://']:
                            entry_raw = scheme + line
                            if validators.url(entry_raw):
                                entry = safe_url_string(entry_raw)
                                if validators.url(entry):
                                    targets.append(entry)
    
    return targets
    
def trace_redirects(target, mobile, options):
    redirect_chain = []
    spoofed_browser = 'chrome' if not(mobile) else 'safari_ios'
    
    location = target
    trace_session = requests.Session()
    
    # max number of redirect = 20 
    # https://chromium.googlesource.com/experimental/chromium/src/+/refs/heads/main/net/url_request/url_request.h#111)
    # static constexpr int kMaxRedirects = 20;
    # https://fetch.spec.whatwg.org/#http-redirect-fetch => "If request’s redirect count is 20, then return a network error."
    max_redirect_number = 20
    redirect_number = 0
    
    while location and (redirect_number <= max_redirect_number):
        redirect_number = redirect_number + 1
        if redirect_number == max_redirect_number:
            print('[!] "%s" is abnormally leading to 20 redirects !' % target)
        
        #print('[+] Checking "%s" with UA "%s"' % (location, spoofed_browser))
        try:
            res = trace_session.get(location, impersonate=spoofed_browser, proxies=set_proxies(options), verify=False, allow_redirects=False)
            res_status_code = res.status_code
        except Exception as e:
            print('[!] Exception while accessing "%s": "%s"' % (location, e))
            break
        
        #print(res_status_code)
        #pprint.pprint(res)
        #pprint.pprint(res.headers)
        #pprint.pprint(res.content)
        
        # 1st method - look for location in returned headers
        if res_status_code in [201, 301, 302, 303, 307, 308]:
            for res_header_key, res_header_value  in res.headers.items():
                if 'location' in res_header_key.lower():
                    url_redirect = res_header_value
                    if urlsplit(url_redirect).scheme == '':
                        # If the redirect is relative then calculate the full URL
                        url_redirect = urljoin(location, url_redirect)
                    
                    redirect_chain.append(("%s | %s header" % (res_status_code, res_header_key), url_redirect))
                    #print('[+] code: %s | current URL : "%s" | redirecting to: "%s"' % (res_status_code, location, url_redirect))
                    if url_redirect != location:
                        location = url_redirect
                    else:
                        location = False
        
        # 2nd - look for HTML meta refresh URL
        elif res_status_code == 200:
            meta_refresh_location = find_meta_refresh(res, redirect_chain)
            if meta_refresh_location:
                location = meta_refresh_location
            else:
                redirect_chain.append(("%s | final" % res_status_code, location))
                location = meta_refresh_location
        
        else:
            location = False
    
    return redirect_chain
    

def print_results(fut_tuple, uniq_urls, options):
    target_and_device, chain = fut_tuple
    
    print("[+] %s" % target_and_device) if not(options.no_verbose) else None
    for link_tuple in chain.result():
        method, link = link_tuple
        if link not in uniq_urls:
            uniq_urls.append(link)
        print(f'{method:18}\t-> "{link}"') if not(options.no_verbose) else None
    print() if not(options.no_verbose) else None
    
    return
    
def generate_output(urls, options):
    with open(path.abspath(options.output_file), mode='w', newline='\n') as fd_out:
        for url in urls:
            fd_out.write(url + '\n')
    return
    
def main():
    global parser
    options = parser.parse_args()
    #pprint.pprint(options)

    if ((options.input_file == None) and (options.URL == None)) or ((options.input_file != None) and (options.URL != None)):
        parser.error('Please specify a valid input file or a valid URL')
        
    targets = list_targets(options)
    
    ## testing
    #targets = ['https://site']
    ##########
    futs = []
    with concurrent.futures.ThreadPoolExecutor(max_workers = options.max_workers) as executor:
        for target in targets:
            if (options.device == DEVICE_DESKTOP) or (options.device == DEVICE_BOTH):
                futs.append((('"%s" | %s' % (target, 'desktop')), executor.submit(functools.partial(trace_redirects, target, False, options))))
            
            if (options.device == DEVICE_MOBILE) or (options.device == DEVICE_BOTH):
                futs.append((('"%s" | %s' % (target, 'mobile')),  executor.submit(functools.partial(trace_redirects, target, True, options))))
    
    
    uniq_urls = []
    for fut_tuple in futs:
        print_results(fut_tuple, uniq_urls, options)
    generate_output(uniq_urls, options)
    
    return

if __name__ == "__main__" :
    main()