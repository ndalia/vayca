import { useLocation, Link } from "wouter";
import { cn } from "@/lib/utils";
import { 
  Home, 
  Compass, 
  PenSquare, 
  Bookmark, 
  User
} from "lucide-react";

export function MobileNav() {
  const [location] = useLocation();
  
  const navItems = [
    { 
      name: "Home", 
      href: "/", 
      icon: Home 
    },
    { 
      name: "Explore", 
      href: "/explore", 
      icon: Compass 
    },
    { 
      name: "Create", 
      href: "/create-itinerary", 
      icon: PenSquare,
      special: true
    },
    { 
      name: "Saved", 
      href: "/saved", 
      icon: Bookmark 
    },
    { 
      name: "Profile", 
      href: "/profile", 
      icon: User 
    },
  ];

  return (
    <div className="fixed bottom-0 left-0 right-0 z-50 bg-white border-t border-gray-200 py-2 sm:hidden">
      <div className="flex justify-around items-center">
        {navItems.map((item) => (
          <Link key={item.href} href={item.href}>
            <div className="flex flex-col items-center justify-center">
              <div 
                className={cn(
                  "p-1 rounded-full",
                  item.special ? "bg-primary text-white" : "",
                  location === item.href && !item.special ? "text-primary" : "text-gray-500"
                )}
              >
                <item.icon 
                  className={cn(
                    item.special ? "h-6 w-6" : "h-5 w-5"
                  )}
                />
              </div>
              <span 
                className={cn(
                  "text-xs mt-1",
                  location === item.href ? "text-primary font-medium" : "text-gray-500"
                )}
              >
                {item.name}
              </span>
            </div>
          </Link>
        ))}
      </div>
    </div>
  );
}