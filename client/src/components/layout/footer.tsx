import { Link } from "wouter";
import { Facebook, Instagram, Twitter, Linkedin } from "lucide-react";

export function Footer() {
  return (
    <footer className="bg-gray-800 text-white">
      <div className="max-w-7xl mx-auto py-12 px-4 overflow-hidden sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-8">
          <div className="col-span-1">
            <h3 className="text-xl font-serif font-bold text-white mb-4">Wanderlust</h3>
            <p className="text-gray-300 text-sm">
              Connecting travelers with personalized recommendations and experiences around the world.
            </p>
            <div className="flex space-x-6 mt-6">
              <a href="#" className="text-gray-400 hover:text-white">
                <Facebook className="h-5 w-5" />
              </a>
              <a href="#" className="text-gray-400 hover:text-white">
                <Instagram className="h-5 w-5" />
              </a>
              <a href="#" className="text-gray-400 hover:text-white">
                <Twitter className="h-5 w-5" />
              </a>
              <a href="#" className="text-gray-400 hover:text-white">
                <Linkedin className="h-5 w-5" />
              </a>
            </div>
          </div>
          
          <div className="col-span-1">
            <h3 className="text-sm font-semibold text-gray-400 tracking-wider uppercase mb-4">Explore</h3>
            <ul className="space-y-4">
              <li>
                <Link href="/explore">
                  <a className="text-base text-gray-300 hover:text-white">Destinations</a>
                </Link>
              </li>
              <li>
                <Link href="/itineraries">
                  <a className="text-base text-gray-300 hover:text-white">Itineraries</a>
                </Link>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Experiences</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Seasonal Picks</a>
              </li>
            </ul>
          </div>
          
          <div className="col-span-1">
            <h3 className="text-sm font-semibold text-gray-400 tracking-wider uppercase mb-4">Community</h3>
            <ul className="space-y-4">
              <li>
                <Link href="/community">
                  <a className="text-base text-gray-300 hover:text-white">Travel Forum</a>
                </Link>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Travel Buddies</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Travel Stories</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Local Guides</a>
              </li>
            </ul>
          </div>
          
          <div className="col-span-1">
            <h3 className="text-sm font-semibold text-gray-400 tracking-wider uppercase mb-4">Support</h3>
            <ul className="space-y-4">
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Help Center</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Contact Us</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Privacy Policy</a>
              </li>
              <li>
                <a href="#" className="text-base text-gray-300 hover:text-white">Terms of Service</a>
              </li>
            </ul>
          </div>
        </div>
        
        <div className="mt-12 border-t border-gray-700 pt-8">
          <p className="text-base text-gray-400 text-center">
            &copy; {new Date().getFullYear()} Wanderlust. All rights reserved.
          </p>
        </div>
      </div>
    </footer>
  );
}
