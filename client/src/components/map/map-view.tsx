import { useEffect, useRef, useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { DestinationCard } from "@/components/destination-card";
import { Skeleton } from "@/components/ui/skeleton";
import { geocodeAddress, popularDestinations } from "@/lib/map-utils";

// Mock map implementation since we can't use Leaflet directly in this example
interface MapViewProps {
  className?: string;
}

export function MapView({ className }: MapViewProps) {
  const [loading, setLoading] = useState(true);
  const [selectedRegion, setSelectedRegion] = useState("all");
  const mapContainerRef = useRef<HTMLDivElement>(null);
  
  // Filtered destinations based on selected region
  const filteredDestinations = popularDestinations.filter(dest => {
    if (selectedRegion === "all") return true;
    
    // Simple region filtering logic - in a real app this would be more sophisticated
    const regions: Record<string, string[]> = {
      "europe": ["France", "Italy", "Greece", "Spain"],
      "asia": ["Japan", "Thailand", "Vietnam"],
      "north-america": ["USA", "Canada"],
      "oceania": ["Australia"],
      "africa": ["South Africa"]
    };
    
    return regions[selectedRegion]?.includes(dest.country);
  });

  // Simulate map loading
  useEffect(() => {
    const timer = setTimeout(() => {
      setLoading(false);
    }, 1000);
    
    return () => clearTimeout(timer);
  }, []);

  return (
    <Card className={className}>
      <div className="relative h-96 bg-cover bg-center" style={{ 
        backgroundImage: "url('https://images.unsplash.com/photo-1526778548025-fa2f459cd5ce?ixlib=rb-1.2.1&auto=format&fit=crop&w=1350&q=80')"
      }} ref={mapContainerRef}>
        {loading ? (
          <div className="absolute inset-0 bg-black bg-opacity-30 flex items-center justify-center">
            <div className="text-center">
              <Skeleton className="h-8 w-40 mx-auto bg-white bg-opacity-10" />
              <Skeleton className="h-10 w-48 mx-auto mt-4 bg-white bg-opacity-10" />
            </div>
          </div>
        ) : (
          <div className="absolute inset-0 bg-black bg-opacity-30 flex items-center justify-center">
            <div className="text-center">
              <p className="text-white text-xl font-medium">Interactive Map</p>
              <Button className="mt-4">
                Enable Map Navigation
              </Button>
            </div>
          </div>
        )}

        {/* Location markers */}
        <div className="absolute top-1/3 left-1/4">
          <div className="location-marker w-4 h-4 bg-primary rounded-full animate-pulse"></div>
        </div>
        <div className="absolute top-1/2 left-1/2">
          <div className="location-marker w-4 h-4 bg-primary rounded-full animate-pulse"></div>
        </div>
        <div className="absolute bottom-1/4 right-1/3">
          <div className="location-marker w-4 h-4 bg-primary rounded-full animate-pulse"></div>
        </div>
      </div>
      
      <CardHeader className="px-4 py-5 border-b border-gray-200">
        <div className="flex flex-wrap items-center justify-between">
          <CardTitle className="text-lg">Popular Destinations</CardTitle>
          <div className="flex mt-2 sm:mt-0">
            <Select value={selectedRegion} onValueChange={setSelectedRegion}>
              <SelectTrigger className="w-[180px]">
                <SelectValue placeholder="All regions" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All regions</SelectItem>
                <SelectItem value="europe">Europe</SelectItem>
                <SelectItem value="asia">Asia</SelectItem>
                <SelectItem value="north-america">North America</SelectItem>
                <SelectItem value="south-america">South America</SelectItem>
                <SelectItem value="africa">Africa</SelectItem>
                <SelectItem value="oceania">Oceania</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      </CardHeader>
      
      <CardContent className="p-4">
        <div className="overflow-x-auto pb-4" style={{ scrollbarWidth: 'none' }}>
          <div className="inline-flex space-x-4 min-w-full">
            {filteredDestinations.map((destination) => (
              <div key={destination.id} className="flex-none w-64">
                <DestinationCard
                  id={destination.id}
                  name={destination.name}
                  country={destination.country}
                  imageUrl={`https://images.unsplash.com/photo-1502602898657-3e91760cbb34?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80`}
                  itineraryCount={Math.floor(Math.random() * 500) + 100}
                />
              </div>
            ))}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
